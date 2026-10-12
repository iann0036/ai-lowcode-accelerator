"""
MCPO process management and MCP configuration handling.
Manages the MCPO subprocess lifecycle and MCP config file generation.
"""
import os
import json
import signal
import subprocess
import threading
import logging
import time
from dataclasses import dataclass
from typing import Dict, List, Any, Optional, Callable

import requests

from config import Config

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("worker")


@dataclass(frozen=True)
class MCPServerEntry:
    """Represents an MCP server entry in the config file."""
    folder_id: str
    url: str
    api_key: str
    flows_checksum: str


def test_mcp_sse_endpoint(url: str, api_key: str, timeout_seconds: int) -> bool:
    """
    Test if an MCP SSE endpoint is reachable.
    GET with x-api-key and Accept: text/event-stream headers.
    """
    try:
        r = requests.get(
            url,
            headers={
                "x-api-key": api_key,
                "Accept": "text/event-stream",
            },
            timeout=timeout_seconds,
            stream=True,
        )
    except Exception as e:
        log.info("MCP SSE test failed (connect): url=%s err=%s", url, e)
        return False

    try:
        r.close()
    except Exception:
        pass

    return True


def _atomic_write_json(path: str, payload: dict) -> None:
    """
    Write JSON atomically: write to temp file, fsync, then rename.
    This ensures the file is always in a consistent state.
    """
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)

    tmp_path = f"{path}.tmp"
    data = json.dumps(payload, indent=2, sort_keys=False)

    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())

    os.replace(tmp_path, path)


def build_mcp_config(entries: List[MCPServerEntry]) -> Dict[str, Any]:
    """
    Build the MCPO config file payload from a list of MCP server entries.
    """
    servers: Dict[str, Any] = {}
    for e in entries:
        servers[e.folder_id] = {
            "type": "sse",
            "url": e.url,
            "headers": {
                "x-api-key": e.api_key,
                "x-flows-checksum": e.flows_checksum,
            },
        }

    return {"mcpServers": servers}


def build_placeholder_config() -> Dict[str, Any]:
    """
    Build a placeholder config for when there are no MCP servers.
    MCPO requires at least one server to start, so we use a placeholder.
    """
    return {
        "mcpServers": {
            "placeholder": {
                "type": "sse",
                "url": "http://localhost:8002/placeholder",
            }
        }
    }


class MCPOManager:
    """
    Manages MCPO subprocess lifecycle and MCP configuration file.

    Key responsibilities:
    - Ensure config file exists (with placeholder if needed)
    - Start/stop MCPO subprocess
    - Update config file when MCP servers change
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self.port = config.mcpo_port
        self.config_path = config.mcpo_config_path
        self.hot_reload = config.mcpo_hot_reload
        self.uvx_path = config.mcpo_uvx_path
        self.extra_args = config.mcpo_extra_args
        self.langflow_mcp_sse_base_url = config.langflow_mcp_sse_base_url
        self.test_timeout = config.mcp_test_timeout

        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()
        self._stopping = False  # Flag to signal watch thread that stop() was called
        self._last_config_json: str = ""
        self._suppress_until: float = 0.0

    # ---------------------------------------------------------------------------
    # Process State
    # ---------------------------------------------------------------------------

    def is_running(self) -> bool:
        """Check if MCPO process is running."""
        with self._proc_lock:
            return self._proc is not None and self._proc.poll() is None

    def _should_suppress_mcpo_line(self, line: str) -> bool:
        """
        Suppress known noisy MCPO stack traces that are non-fatal and cause log spam.
        """
        now = time.time()
        if self._suppress_until and now < self._suppress_until:
            if "Successfully connected to new server" in line:
                return False
            if "Config reload completed successfully" in line:
                return False
            return True

        if "Attempted to exit cancel scope in a different task" in line:
            log.warning(
                "MCPO noisy anyio cancel-scope error suppressed; connection will retry"
            )
            self._suppress_until = now + 1.5
            return True

        return False

    # ---------------------------------------------------------------------------
    # Config File Management
    # ---------------------------------------------------------------------------

    def ensure_config_file_exists(self) -> None:
        """
        Ensure the MCP config file exists.
        Creates with placeholder if missing (MCPO crashes on empty config).
        """
        if os.path.exists(self.config_path):
            return

        # Create with placeholder to prevent MCPO crash
        payload = build_placeholder_config()
        _atomic_write_json(self.config_path, payload)
        log.info("Created MCP config file with placeholder: %s", self.config_path)

    def langflow_sse_url(self, folder_id: str) -> str:
        """Build the Langflow MCP SSE URL for a folder."""
        return f"{self.langflow_mcp_sse_base_url}/{folder_id}/sse"

    def write_config(self, payload: Dict[str, Any]) -> bool:
        """
        Write MCP config to file if it has changed.
        Returns True if the file was updated.
        """
        self.ensure_config_file_exists()

        config_json = json.dumps(payload, indent=2, sort_keys=False)
        if config_json == self._last_config_json:
            return False

        _atomic_write_json(self.config_path, payload)
        self._last_config_json = config_json
        log.debug("MCP config written to %s", self.config_path)
        return True

    # ---------------------------------------------------------------------------
    # Process Management
    # ---------------------------------------------------------------------------

    def start(self, on_exit: Optional[Callable[[int], None]] = None) -> None:
        """
        Start MCPO subprocess.

        Args:
            on_exit: Callback invoked when MCPO exits (receives exit code).
                     Not called if stop() was explicitly called.
        """
        self.ensure_config_file_exists()

        args = [
            self.uvx_path,
            "mcpo",
            "--port", str(self.port),
            "--config", self.config_path,
        ]
        if self.hot_reload:
            args.append("--hot-reload")
        if self.extra_args:
            args.extend(self.extra_args.split())

        log.info("Starting MCPO: %s", " ".join(args))

        with self._proc_lock:
            if self._proc is not None and self._proc.poll() is None:
                log.info("MCPO already running; start() ignored.")
                return

            self._stopping = False  # Reset stopping flag for new process
            self._proc = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            # Capture the process reference while still holding the lock
            proc = self._proc

        def _watch() -> None:
            # proc is a local copy captured at start time
            # This ensures we have a valid reference even if stop() is called
            if proc is None:
                return

            try:
                if proc.stdout:
                    for line in proc.stdout:
                        # Check if we should stop reading (stop() was called)
                        with self._proc_lock:
                            if self._stopping:
                                break
                        line = line.rstrip("\n")
                        if self._should_suppress_mcpo_line(line):
                            continue
                        log.info("MCPO: %s", line)
            except Exception as e:
                # This can happen if the process is killed while reading
                with self._proc_lock:
                    if not self._stopping:
                        log.warning("MCPO log stream error: %s", e)

            code = proc.wait()

            # Only log error and call on_exit if this wasn't an explicit stop
            with self._proc_lock:
                was_stopped = self._stopping

            if was_stopped:
                log.info("MCPO process stopped: code=%s", code)
            else:
                log.error("MCPO process exited unexpectedly: code=%s", code)
                if on_exit is not None:
                    try:
                        on_exit(code)
                    except Exception as e:
                        log.error("MCPO on_exit callback failed: %s", e)

        threading.Thread(target=_watch, name="mcpo_watch", daemon=True).start()

    def stop(self, timeout_seconds: int = 5) -> None:
        """Stop MCPO subprocess gracefully."""
        with self._proc_lock:
            self._stopping = True  # Signal watch thread to stop
            proc = self._proc
            self._proc = None

        if proc is None:
            return

        try:
            proc.send_signal(signal.SIGTERM)
        except Exception:
            pass

        try:
            proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass

    # ---------------------------------------------------------------------------
    # High-Level Build
    # ---------------------------------------------------------------------------

    def build_entries_from_flows(
        self,
        mcp_flows_by_folder: Dict[str, List[str]],
        folder_to_user_id: Dict[str, str],
        get_user_api_key_fn: Callable[[str], str],
        generate_checksum_fn: Callable[[List[str]], str],
    ) -> List[MCPServerEntry]:
        """
        Build MCP server entries from MCP-enabled flows.

        Args:
            mcp_flows_by_folder: Map of folder_id -> list of flow strings for checksum
            folder_to_user_id: Map of folder_id -> user_id
            get_user_api_key_fn: Function to get/create API key for a user
            generate_checksum_fn: Function to generate checksum from flow strings

        Returns:
            List of MCPServerEntry for folders that pass SSE connection test.
        """
        entries: List[MCPServerEntry] = []

        for folder_id in sorted(mcp_flows_by_folder.keys()):
            user_id = (folder_to_user_id.get(folder_id) or "").strip()
            if not user_id:
                continue

            # Get API key for the user
            try:
                api_key = get_user_api_key_fn(user_id)
            except Exception as e:
                log.info(
                    "Skipping folder (api key failure): folder_id=%s user_id=%s err=%s",
                    folder_id, user_id, e
                )
                continue

            checksum = generate_checksum_fn(mcp_flows_by_folder[folder_id])
            url = self.langflow_sse_url(folder_id)

            # Test SSE endpoint before adding
            if test_mcp_sse_endpoint(url, api_key, timeout_seconds=self.test_timeout):
                entries.append(MCPServerEntry(
                    folder_id=folder_id,
                    url=url,
                    api_key=api_key,
                    flows_checksum=checksum
                ))
            else:
                log.info("Skipping folder (SSE test failed): folder_id=%s url=%s", folder_id, url)

        return entries

#!/usr/bin/env python3
"""
Worker service for synchronizing Langflow MCP tools to OpenWebUI.

This service:
1. Polls Langflow database for MCP-enabled flows
2. Generates MCPO configuration for discovered flows
3. Updates OpenWebUI tool servers (per-user and system-wide)
4. Manages the MCPO subprocess lifecycle
"""
import os
import sys
import time
import signal
import threading
import logging
import json
from contextlib import asynccontextmanager

from typing import Dict, List

from dotenv import load_dotenv
from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from config import (
    Config,
    load_config,
    log_config,
    SERVICE_VERSION,
)
from db import DBManager
from mcpo import MCPOManager, build_mcp_config, build_placeholder_config
from openwebui import update_system_tool_servers
import github as github_integration

# ---------------------------------------------------------------------------
# Logging Setup
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("worker")

# ---------------------------------------------------------------------------
# Global State
# ---------------------------------------------------------------------------

_shutdown = threading.Event()
_cached_mcp_json: str = ""

# These are initialized in main() and used by lifespan
_db: DBManager      | None = None
_mcpo: MCPOManager  | None = None
_config: Config     | None = None


# ---------------------------------------------------------------------------
# Database Polling
# ---------------------------------------------------------------------------

def _is_chat_input_component_value(key: str, value: object) -> bool:
    """Return True when a value clearly identifies Langflow's ChatInput component."""
    if not isinstance(value, str):
        return False
    candidate = value.strip()
    if not candidate:
        return False

    lowered = candidate.lower()
    normalized = "".join(ch for ch in lowered if ch not in " _-")

    if key == "id":
        return lowered == "chatinput" or lowered.startswith("chatinput-")

    return normalized == "chatinput"


def _flow_has_chat_input_component(flow: Dict[str, object]) -> bool:
    """
    Detect whether a flow contains a Chat Input component.
    We only inspect node identity fields (IDs/types/names), not arbitrary text fields.
    """
    raw_data = flow.get("data")
    flow_data: object
    if isinstance(raw_data, dict):
        flow_data = raw_data
    else:
        try:
            flow_data = json.loads(str(raw_data or "{}"))
        except Exception:
            return False

    if not isinstance(flow_data, dict):
        return False

    nodes = flow_data.get("nodes")
    if not isinstance(nodes, list):
        return False

    node_identity_keys = ("id", "type", "name", "display_name", "component_name")
    for node in nodes:
        if not isinstance(node, dict):
            continue

        for key in node_identity_keys:
            if _is_chat_input_component_value(key, node.get(key)):
                return True

        node_data = node.get("data")
        if isinstance(node_data, dict):
            for key in node_identity_keys:
                if _is_chat_input_component_value(key, node_data.get(key)):
                    return True

            embedded_node = node_data.get("node")
            if isinstance(embedded_node, dict):
                for key in node_identity_keys:
                    if _is_chat_input_component_value(key, embedded_node.get(key)):
                        return True

    return False


def poll_database(db: DBManager, mcpo: MCPOManager, config: Config) -> int:
    """
    Poll Langflow database and update MCPO config + OpenWebUI tool servers.
    Returns the number of MCP servers in the config.
    """
    global _cached_mcp_json

    try:
        flows = db.fetch_langflow_flows()
    except Exception as e:
        log.warning("Database poll failed: %s", e)
        return 0

    # Group MCP-enabled flows by folder
    mcp_flows_by_folder: Dict[str, List[str]] = {}
    folder_to_user_id: Dict[str, str] = {}
    folder_to_email: Dict[str, str] = {}
    folder_to_name: Dict[str, str] = {}

    for flow in flows:
        github_integration.queue_publish_flow(flow, config)

        if not bool(flow.get("mcp_enabled")):
            continue

        if not _flow_has_chat_input_component(flow):
            continue

        folder_id = str(flow.get("folder_id", "")).strip()
        user_id = str(flow.get("user_id", "")).strip()
        if not folder_id or not user_id:
            continue

        # Build flow string for checksum (matches Go format)
        folder_name = str(flow.get("folder_name", ""))
        flow_id = str(flow.get("id", ""))
        name = str(flow.get("name", ""))
        description = str(flow.get("description", ""))
        data = str(flow.get("data", ""))

        flow_str = f"{folder_name}:{flow_id}:{name}:{description}:{data}"
        mcp_flows_by_folder.setdefault(folder_id, []).append(flow_str)
        folder_to_user_id[folder_id] = user_id
        folder_to_email[folder_id] = str(flow.get("username", ""))
        folder_to_name[folder_id] = folder_name

    # Build MCP server entries (includes SSE connection test)
    entries = mcpo.build_entries_from_flows(
        mcp_flows_by_folder=mcp_flows_by_folder,
        folder_to_user_id=folder_to_user_id,
        get_user_api_key_fn=db.get_or_create_langflow_user_api_key,
        generate_checksum_fn=db.generate_flows_checksum,
    )

    # Build config payload
    if entries:
        payload = build_mcp_config(entries)
    else:
        payload = build_placeholder_config()

    # Check if config changed
    config_json = json.dumps(payload, indent=2, sort_keys=False)
    config_changed = (config_json != _cached_mcp_json)

    if config_changed:
        mcpo.write_config(payload)
        _cached_mcp_json = config_json

        # Log summary only when config changes
        db.log_poll_summary(flows)
        log.info(
            "MCP config updated: %d servers configured (from %d potential folders)",
            len(entries), len(mcp_flows_by_folder)
        )

        # Update OpenWebUI tool servers
        if db.has_openwebui_db:
            _update_openwebui_tool_servers(
                db=db,
                config=config,
                entries=entries,
                folder_to_email=folder_to_email,
                folder_to_name=folder_to_name,
            )

    return len(entries)


def _update_openwebui_tool_servers(
    db: DBManager,
    config: Config,
    entries: List,
    folder_to_email: Dict[str, str],
    folder_to_name: Dict[str, str],
) -> None:
    """
    Update OpenWebUI tool servers based on the generated MCP config.
    - Folders owned by sync_username become system-wide tool servers
    - Other folders become per-user tool servers
    """
    sync_username = config.sync_username

    user_folders: Dict[str, List[str]] = {}
    system_folders: List[str] = []

    for entry in entries:
        folder_id = entry.folder_id
        user_email = folder_to_email.get(folder_id, "")

        if sync_username and user_email == sync_username:
            system_folders.append(folder_id)
        elif user_email:
            user_folders.setdefault(user_email, []).append(folder_id)

    # Update system tool servers (via API)
    if system_folders:
        try:
            db.ensure_openwebui_api_keys_enabled()
            admin_key = db.get_openwebui_admin_api_key()
            update_system_tool_servers(
                config=config,
                admin_api_key=admin_key,
                folder_ids=system_folders,
                folder_names=folder_to_name,
            )
        except Exception as e:
            log.warning("Failed to update system tool servers: %s", e)

    # Update per-user tool servers (via database). The browser fetches and calls
    # these, so they need the browser-reachable MCPO URL.
    mcpo_base_url = config.mcpo_url_client
    updated_users = 0

    for user_email, folder_ids in user_folders.items():
        try:
            did_update = db.upsert_openwebui_user_tool_servers(
                user_email=user_email,
                folder_ids=folder_ids,
                mcpo_base_url=mcpo_base_url,
            )
            if did_update:
                updated_users += 1
        except Exception as e:
            log.warning("Failed to update user tool servers: email=%s err=%s", user_email, e)

    log.info(
        "OpenWebUI updated: system_folders=%d user_folders=%d users_modified=%d",
        len(system_folders), len(user_folders), updated_users
    )


# ---------------------------------------------------------------------------
# Background Threads
# ---------------------------------------------------------------------------

def start_heartbeat_thread(db: DBManager, config: Config, interval_seconds: int = 60) -> None:
    """Start a heartbeat thread that logs health status periodically."""
    def _run() -> None:
        while not _shutdown.is_set():
            time.sleep(interval_seconds)
            if _shutdown.is_set():
                break
            log.info("Heartbeat: healthy")
            db.check_and_log_status()

            # DEBUG DIAGNOSTICS BEGIN
            if config.debug_enabled:
                try:
                    rss_kb = None
                    if os.path.exists("/proc/self/statm"):
                        with open("/proc/self/statm", "r", encoding="utf-8") as f:
                            parts = f.read().split()
                        if len(parts) >= 2:
                            rss_pages = int(parts[1])
                            rss_kb = (rss_pages * os.sysconf("SC_PAGE_SIZE")) // 1024
                    log.info(
                        "Diag: threads=%d rss_kb=%s",
                        threading.active_count(),
                        rss_kb if rss_kb is not None else "unknown",
                    )
                except Exception as e:
                    log.debug("Diag: failed to collect runtime stats: %s", e)
            # DEBUG DIAGNOSTICS END

    threading.Thread(target=_run, name="heartbeat", daemon=True).start()


def start_database_poller_thread(
    db: DBManager,
    mcpo: MCPOManager,
    config: Config,
) -> None:
    """Start the database poller thread."""
    def _run() -> None:
        log.info("Database poller started (interval=%ds)", config.poll_interval_seconds)
        while not _shutdown.is_set():
            poll_database(db, mcpo, config)
            time.sleep(config.poll_interval_seconds)

    threading.Thread(target=_run, name="db_poller", daemon=True).start()


def start_github_repo_poller_thread(
    db: DBManager,
    config: Config,
    shutdown_event: threading.Event,
) -> None:
    """Start the GitHub repository poller thread (if enabled)."""
    def _run() -> None:
        github_integration.start_github_repo_poller(db, config, shutdown_event=shutdown_event)

    threading.Thread(target=_run, name="github_repo_poller", daemon=True).start()


# ---------------------------------------------------------------------------
# HTTP Server with Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Manage application lifespan events.

    Startup: Log that the server is ready.
    Shutdown: Signal background threads to stop and clean up MCPO subprocess.
    """
    # Startup
    log.info("FastAPI application started")
    yield
    # Shutdown - triggered by uvicorn's signal handling (SIGINT/SIGTERM)
    log.info("Shutdown signal received, cleaning up...")
    _shutdown.set()

    if _mcpo is not None:
        try:
            _mcpo.stop()
            log.info("MCPO subprocess stopped")
        except Exception as e:
            # Log the error during shutdown but don't raise - we want shutdown to complete
            log.warning("Error stopping MCPO subprocess during shutdown: %s", e)


app = FastAPI(
    title="Worker Service",
    version=SERVICE_VERSION,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.get("/health")
def health_get():
    """
    Health check endpoint.

    Returns the service health status and version information.
    Used by load balancers and orchestration systems to verify service availability.
    """
    return {"status": "healthy", "version": SERVICE_VERSION}


@app.head("/health")
def health_head():
    """
    Health check endpoint (HEAD method).

    Returns an empty 200 response for lightweight health probes.
    """
    return Response(status_code=200)


@app.get("/")
def home_get():
    """
    Root endpoint providing service information.

    Returns basic service metadata including name, version, and available endpoints.
    """
    return {
        "message": "AI Workflow Builder - Worker Service",
        "version": SERVICE_VERSION,
        "endpoints": {"health": "/health"},
    }


@app.head("/")
def home_head():
    """
    Root endpoint (HEAD method).

    Returns an empty 200 response for lightweight connectivity checks.
    """
    return Response(status_code=200)


# ---------------------------------------------------------------------------
# Main Entry Point
# ---------------------------------------------------------------------------

def main() -> int:
    """Main entry point for the worker service."""
    global _db, _mcpo, _config

    load_dotenv()

    _config = load_config()
    log_config(_config, log)

    # Initialize database connections
    _db = DBManager(
        langflow_dsn=_config.langflow_dsn,
        openwebui_dsn=_config.openwebui_dsn,
    )
    _db.connect_initial()

    # Initialize MCPO manager
    _mcpo = MCPOManager(_config)
    _mcpo.ensure_config_file_exists()

    # Initial poll to generate MCP configuration
    poll_database(_db, _mcpo, _config)

    # Start MCPO (uses hot-reload to pick up config changes)
    def _mcpo_exited(code: int) -> None:
        log.error("MCPO exited (code=%s). Terminating worker.", code)
        _shutdown.set()
        # This runs on the mcpo_watch thread, where sys.exit() would only unwind
        # that thread and leave the worker serving traffic without MCPO. Signal
        # the process so uvicorn runs its normal shutdown path.
        os.kill(os.getpid(), signal.SIGTERM)

    _mcpo.start(on_exit=_mcpo_exited)

    # Start background threads
    start_heartbeat_thread(db=_db, config=_config, interval_seconds=60)
    start_database_poller_thread(db=_db, mcpo=_mcpo, config=_config)
    start_github_repo_poller_thread(db=_db, config=_config, shutdown_event=_shutdown)

    log.info("HTTP server starting on port %d", _config.port)

    # Let uvicorn handle signals natively - shutdown cleanup is done in lifespan
    server = uvicorn.Server(
        uvicorn.Config(
            app=app,
            host="0.0.0.0",
            port=_config.port,
            log_level="warning",  # Reduce uvicorn noise
            access_log=False,     # Disable access logs (health checks are noisy)
        )
    )
    server.run()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

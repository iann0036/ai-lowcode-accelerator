"""
Configuration management for the worker service.
All environment variables and constants are centralized here.
"""
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Base URL where MCPO is reachable from users' browsers, which fetch and call
# the per-user tool servers written into OpenWebUI user settings.
DEFAULT_MCPO_HOST_CLIENT = "http://localhost:8002"

# Base URL where MCPO is reachable from the OpenWebUI container, which fetches
# and calls the system-wide tool servers server-side.
DEFAULT_MCPO_HOST_SERVER = "http://worker:8002"

# API key name used for Langflow user authentication
API_KEY_NAME = "Sync to Open WebUI [DO NOT DELETE]"

# Service version
SERVICE_VERSION = "1.0.0"

# Default port for the HTTP server
DEFAULT_PORT = "8080"

# Default MCPO port
DEFAULT_MCPO_PORT = 8002

# Default MCP config path
DEFAULT_MCP_CONFIG_PATH = "/tmp/mcp-servers.json"

# Default UVX path
DEFAULT_UVX_PATH = "/root/.local/bin/uvx"

# Default Langflow MCP SSE base URL
DEFAULT_LANGFLOW_MCP_SSE_BASE_URL = "http://langflow:7860/api/v1/mcp/project"

# Default MCP test timeout in seconds
DEFAULT_MCP_TEST_TIMEOUT = 10

# Default database poll interval in seconds
DEFAULT_POLL_INTERVAL_SECONDS = 30

# Default GitHub poller interval in seconds
DEFAULT_GITHUB_POLLER_INTERVAL_SECONDS = 60

# Default GitHub publish debounce in seconds
DEFAULT_GITHUB_PUBLISH_DEBOUNCE_SECONDS = 30

# Default GitHub publish startup delay in seconds
DEFAULT_GITHUB_PUBLISH_STARTUP_DELAY_SECONDS = 0

# Default behavior: skip publishing existing flows on startup
DEFAULT_GITHUB_PUBLISH_SKIP_EXISTING_ON_STARTUP = True

# Default interval for aggregated GitHub publish skip logs (seconds)
DEFAULT_GITHUB_PUBLISH_SKIP_LOG_INTERVAL_SECONDS = 60

@dataclass
class Config:
    """Application configuration loaded from environment variables."""

    # Database URLs
    langflow_dsn: str
    openwebui_dsn: str

    # HTTP server
    port: int

    # OpenWebUI API endpoint
    openwebui_endpoint: str

    # Database poller interval in seconds
    poll_interval_seconds: int

    # MCPO configuration
    mcpo_url_client: str
    mcpo_url_server: str
    mcpo_port: int
    mcpo_config_path: str
    mcpo_hot_reload: bool
    mcpo_uvx_path: str
    mcpo_extra_args: str

    # Langflow MCP SSE base URL
    langflow_mcp_sse_base_url: str

    # MCP connection test timeout
    mcp_test_timeout: int

    # Sync username (folders owned by this user become system-wide tool servers)
    sync_username: str

    # GitHub integration
    github_publishing_enabled: bool
    github_repo_polling_enabled: bool
    github_repo_polling_use_different_flow_ids: bool
    github_poller_interval_seconds: int
    github_publish_debounce_seconds: int
    github_publish_startup_delay_seconds: int
    github_publish_skip_existing_on_startup: bool
    github_publish_skip_log_interval_seconds: int
    github_app_id: str
    github_app_installation_id: str
    github_app_private_key: str
    github_publish_repo: str
    debug_enabled: bool

def parse_duration_seconds(value: str, default_seconds: int) -> int:
    """
    Parse a duration string (e.g., "30s", "1m", "1h") into seconds.
    Falls back to default_seconds if parsing fails.
    """
    if not value:
        return default_seconds

    raw = value.strip().lower()
    try:
        if raw.endswith("s"):
            return int(raw[:-1])
        if raw.endswith("m"):
            return int(raw[:-1]) * 60
        if raw.endswith("h"):
            return int(raw[:-1]) * 3600
        return int(raw)
    except (ValueError, TypeError):
        return default_seconds


_MCPO_FOLDER_PATH_RE = re.compile(
    r"^/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/?$"
)


def is_mcpo_tool_server_url(url: Any) -> bool:
    """
    True if `url` is one of our MCPO folder endpoints (base URL + folder id).

    Matched on the path rather than the base URL so that entries written with an
    earlier MCPO_HOST_CLIENT/MCPO_HOST_SERVER value are still recognised, and
    therefore replaced, when those values change.
    """
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if not parsed.scheme or not parsed.netloc:
        return False
    return bool(_MCPO_FOLDER_PATH_RE.match(parsed.path))


def parse_bool_env(name: str, default: bool) -> bool:
    """Parse a boolean from an environment variable."""
    raw = os.getenv(name, "").strip().lower()
    if raw == "":
        return default
    return raw in ("1", "true", "yes", "on", "enabled")


def load_config() -> Config:
    """Load configuration from environment variables."""
    debounce_seconds = parse_duration_seconds(
        os.getenv("GITHUB_PUBLISH_DEBOUNCE_SECONDS", str(DEFAULT_GITHUB_PUBLISH_DEBOUNCE_SECONDS)),
        DEFAULT_GITHUB_PUBLISH_DEBOUNCE_SECONDS,
    )
    if debounce_seconds < 5:
        debounce_seconds = 5
    elif debounce_seconds > 3600:
        debounce_seconds = 3600

    startup_delay_seconds = parse_duration_seconds(
        os.getenv(
            "GITHUB_PUBLISH_STARTUP_DELAY_SECONDS",
            str(DEFAULT_GITHUB_PUBLISH_STARTUP_DELAY_SECONDS),
        ),
        DEFAULT_GITHUB_PUBLISH_STARTUP_DELAY_SECONDS,
    )
    if startup_delay_seconds < 0:
        startup_delay_seconds = 0
    elif startup_delay_seconds > 3600:
        startup_delay_seconds = 3600

    skip_log_interval_seconds = parse_duration_seconds(
        os.getenv(
            "GITHUB_PUBLISH_SKIP_LOG_INTERVAL_SECONDS",
            str(DEFAULT_GITHUB_PUBLISH_SKIP_LOG_INTERVAL_SECONDS),
        ),
        DEFAULT_GITHUB_PUBLISH_SKIP_LOG_INTERVAL_SECONDS,
    )
    if skip_log_interval_seconds < 10:
        skip_log_interval_seconds = 10
    elif skip_log_interval_seconds > 3600:
        skip_log_interval_seconds = 3600

    return Config(
        langflow_dsn=os.getenv("LANGFLOW_DATABASE_URL", "").strip(),
        openwebui_dsn=os.getenv("OPENWEBUI_DATABASE_URL", "").strip(),
        port=int(os.getenv("PORT", DEFAULT_PORT).strip() or DEFAULT_PORT),
        openwebui_endpoint=os.getenv("OPENWEBUI_ENDPOINT", "http://host.docker.internal:9999").strip(),
        poll_interval_seconds=parse_duration_seconds(
            os.getenv("DATABASE_POLLER_INTERVAL", "30s"),
            DEFAULT_POLL_INTERVAL_SECONDS
        ),
        mcpo_url_client=(os.getenv("MCPO_HOST_CLIENT", "").strip() or DEFAULT_MCPO_HOST_CLIENT).rstrip("/"),
        mcpo_url_server=(os.getenv("MCPO_HOST_SERVER", "").strip() or DEFAULT_MCPO_HOST_SERVER).rstrip("/"),
        mcpo_port=int(os.getenv("MCPO_PORT", str(DEFAULT_MCPO_PORT)).strip() or DEFAULT_MCPO_PORT),
        mcpo_config_path=os.getenv("MCPO_CONFIG_PATH", DEFAULT_MCP_CONFIG_PATH).strip(),
        mcpo_hot_reload=parse_bool_env("MCPO_HOT_RELOAD", True),
        mcpo_uvx_path=os.getenv("MCPO_UVX_PATH", DEFAULT_UVX_PATH).strip(),
        mcpo_extra_args=os.getenv("MCPO_EXTRA_ARGS", "").strip(),
        langflow_mcp_sse_base_url=os.getenv(
            "LANGFLOW_MCP_SSE_BASE_URL",
            DEFAULT_LANGFLOW_MCP_SSE_BASE_URL
        ).strip().rstrip("/"),
        mcp_test_timeout=int(os.getenv("MCP_TEST_TIMEOUT_SECONDS", str(DEFAULT_MCP_TEST_TIMEOUT)).strip() or DEFAULT_MCP_TEST_TIMEOUT),
        sync_username=os.getenv("GITHUB_REPO_SYNC_USERNAME", "").strip(),
        github_publishing_enabled=parse_bool_env("GITHUB_PUBLISHING_ENABLED", True),
        github_repo_polling_enabled=parse_bool_env("GITHUB_REPO_POLLING_ENABLED", False),
        github_repo_polling_use_different_flow_ids=parse_bool_env("GITHUB_REPO_POLLING_USE_DIFFERENT_FLOW_IDS", False),
        github_poller_interval_seconds=parse_duration_seconds(
            os.getenv("GITHUB_POLLER_INTERVAL", f"{DEFAULT_GITHUB_POLLER_INTERVAL_SECONDS}s"),
            DEFAULT_GITHUB_POLLER_INTERVAL_SECONDS,
        ),
        github_publish_debounce_seconds=debounce_seconds,
        github_publish_startup_delay_seconds=startup_delay_seconds,
        github_publish_skip_existing_on_startup=parse_bool_env(
            "GITHUB_PUBLISH_SKIP_EXISTING_ON_STARTUP",
            DEFAULT_GITHUB_PUBLISH_SKIP_EXISTING_ON_STARTUP,
        ),
        github_publish_skip_log_interval_seconds=skip_log_interval_seconds,
        github_app_id=os.getenv("GITHUB_APP_ID", "").strip(),
        github_app_installation_id=os.getenv("GITHUB_APP_INSTALLATION_ID", "").strip(),
        github_app_private_key=os.getenv("GITHUB_APP_PRIVATE_KEY", "").strip(),
        github_publish_repo=os.getenv("GITHUB_PUBLISH_REPO", "").strip(),
        debug_enabled=parse_bool_env("DEBUG", False),
    )


def log_config(config: Config, logger) -> None:
    """Log the effective configuration (masking sensitive values)."""
    logger.info(
        "Config: port=%d poll_interval=%ds mcpo_port=%d",
        config.port, config.poll_interval_seconds, config.mcpo_port
    )
    logger.info(
        "Config: langflow_db=%s openwebui_db=%s openwebui_api=%s",
        "connected" if config.langflow_dsn else "none",
        "connected" if config.openwebui_dsn else "none",
        config.openwebui_endpoint or "none"
    )
    if config.sync_username:
        logger.info("Config: sync_username=%s (system tool servers enabled)", config.sync_username)
    logger.info(
        "Config: github_publishing=%s github_repo_polling=%s github_repo_polling_use_different_flow_ids=%s github_poller_interval=%ds github_publish_debounce=%ds github_publish_startup_delay=%ds",
        config.github_publishing_enabled,
        config.github_repo_polling_enabled,
        config.github_repo_polling_use_different_flow_ids,
        config.github_poller_interval_seconds,
        config.github_publish_debounce_seconds,
        config.github_publish_startup_delay_seconds,
    )
    logger.info(
        "Config: github_publish_skip_existing_on_startup=%s",
        config.github_publish_skip_existing_on_startup,
    )
    logger.info(
        "Config: github_publish_skip_log_interval=%ds",
        config.github_publish_skip_log_interval_seconds,
    )
    logger.info("Config: debug=%s", config.debug_enabled)

"""
OpenWebUI API integration for system-wide tool server management.
Handles updating tool servers via the OpenWebUI REST API.
"""
import logging
from typing import Dict, List
import requests
import os

from config import Config, is_mcpo_tool_server_url

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("worker")


def update_system_tool_servers(
    config: Config,
    admin_api_key: str,
    folder_ids: List[str],
    folder_names: Dict[str, str],
) -> bool:
    """
    Update OpenWebUI system-wide tool servers via the API.

    This removes existing MCP entries (matching our URL prefix) and adds new
    entries for the specified folder IDs.

    Args:
        config: Application configuration
        admin_api_key: Admin API key for authentication
        folder_ids: List of folder IDs to add as tool servers
        folder_names: Map of folder_id -> folder_name for display

    Returns:
        True if the configuration was updated successfully.
    """
    folder_ids = [f for f in folder_ids if f]
    if not folder_ids:
        return False

    openwebui_endpoint = config.openwebui_endpoint
    if not openwebui_endpoint:
        log.warning("OPENWEBUI_ENDPOINT is empty; skipping system tool servers update.")
        return False

    headers = {
        "Authorization": f"Bearer {admin_api_key}",
        "Accept": "application/json",
    }

    # Get current tool server configuration
    try:
        r = requests.get(
            f"{openwebui_endpoint.rstrip('/')}/api/v1/configs/tool_servers",
            headers=headers,
            timeout=30
        )
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        log.warning("OpenWebUI system tool servers GET failed: %s", e)
        return False

    # Parse existing connections
    existing = data.get("TOOL_SERVER_CONNECTIONS", [])
    if not isinstance(existing, list):
        existing = []

    # Filter out existing MCP tool servers (ours, whatever base URL they carry)
    filtered: List[dict] = []
    for c in existing:
        if isinstance(c, dict):
            if is_mcpo_tool_server_url(c.get("url")):
                continue  # Remove existing MCP servers
            filtered.append(c)

    # Add new MCP tool servers. OpenWebUI fetches and calls these from its own
    # container, so they need the container-reachable MCPO URL.
    for folder_id in sorted(set(folder_ids)):
        name = folder_names.get(folder_id) or folder_id
        filtered.append({
            "url": f"{config.mcpo_url_server}/{folder_id}",
            "path": "openapi.json",
            "type": "openapi",
            "auth_type": "none",
            "key": "",
            "config": {
                "enable": True,
                "access_control": {
                    "read": {"group_ids": [], "user_ids": []},
                    "write": {"group_ids": [], "user_ids": []},
                },
            },
            "spec_type": "url",
            "spec": "",
            "info": {
                "id": folder_id,
                "name": name,
                "description": f"{name} MCP Server",
            },
        })

    payload = {"TOOL_SERVER_CONNECTIONS": filtered}

    # Update tool server configuration
    try:
        r2 = requests.post(
            f"{openwebui_endpoint.rstrip('/')}/api/v1/configs/tool_servers",
            headers={**headers, "Content-Type": "application/json"},
            json=payload,
            timeout=30,
        )
        r2.raise_for_status()
    except Exception as e:
        log.warning("OpenWebUI system tool servers POST failed: %s", e)
        return False

    log.info("Updated OpenWebUI system tool servers: added=%d", len(set(folder_ids)))
    return True

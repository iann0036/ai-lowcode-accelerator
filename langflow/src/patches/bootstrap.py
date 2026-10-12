import os
import sys


def _stderr_patch_enabled() -> bool:
    return os.getenv("LANGFLOW_ENABLE_STDERR_PATCH", "False").lower() == "true"


def _mcp_patch_enabled() -> bool:
    return os.getenv("LANGFLOW_ENABLE_MCP_PATCH", "False").lower() == "true"


def _oauth_patch_enabled() -> bool:
    oauth_mode = os.getenv("LANGFLOW_OAUTH_MODE", "disabled")

    if oauth_mode == "federation":
        required_variables = [
            "LANGFLOW_OAUTH_REDIRECT_URI_BASE",
        ]
    elif oauth_mode == "oidc":
        required_variables = [
            "LANGFLOW_OAUTH_REDIRECT_URI_BASE",
            "LANGFLOW_OIDC_AUTHORIZE_ENDPOINT",
            "LANGFLOW_OIDC_CLIENT_ID",
            "LANGFLOW_OIDC_TOKEN_ENDPOINT",
        ]
    else:
        return False

    return all(os.getenv(v) for v in required_variables)


def bootstrap_patches():
    # Stderr patch
    # Hides warnings or other log items from stderr that would otherwise floods the logs
    if _stderr_patch_enabled():
        try:
            from patches.stderr.stderr_filter import StderrFilter
            sys.stderr = StderrFilter(sys.stderr)
            print("ℹ Stderr patch applied.")
        except Exception as exc:
            raise RuntimeError(f"Failed to apply Stderr patch: {exc}") from exc

    # MCP patch
    # Extends https://github.com/langflow-ai/langflow/blob/main/src/backend/base/langflow/api/v1/mcp_projects.py
    if _mcp_patch_enabled():
        try:
            from patches.mcp.server_naming import apply_server_naming_patch
            apply_server_naming_patch()
            print("ℹ MCP patch applied.")
        except Exception as exc:
            raise RuntimeError(f"Failed to apply MCP patch: {exc}") from exc

    # OAuth patch
    # Extends https://github.com/langflow-ai/langflow/blob/main/src/backend/base/langflow/api/v1/login.py
    if _oauth_patch_enabled():
        try:
            from patches.oauth.patch import apply_oauth_patch
            apply_oauth_patch()
            print(f"ℹ OAuth patch applied ({os.getenv('LANGFLOW_OAUTH_MODE')} mode).")
        except Exception as exc:
            raise RuntimeError(f"Failed to apply OAuth patch: {exc}") from exc
    else:
        print("ℹ OAuth not configured. Skipping OAuth patch.")

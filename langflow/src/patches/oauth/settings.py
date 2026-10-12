from dataclasses import dataclass
import os


@dataclass
class OAuthPatchSettings:
    oauth_mode: str
    oauth_path_to_api_base: str
    oauth_path_to_start_flow: str
    oauth_redirect_uri_base: str | None
    oauth_sign_in_button_label: str
    oauth_start_flow_port: str
    oidc_authorize_endpoint: str | None
    oidc_callback_backoff_seconds: float
    oidc_callback_max_attempts: int
    oidc_callback_should_redirect_on_token_exchange_failure: bool
    oidc_client_id: str | None
    oidc_client_secret: str | None
    oidc_issuer: str
    oidc_jwks_url: str
    oidc_path_to_callback: str
    oidc_scope: str
    oidc_token_endpoint: str | None


def get_oauth_patch_settings() -> OAuthPatchSettings:
    # Valid OAuth modes: 'disabled', 'federation' (eg. Google), or 'oidc' (eg. Azure)
    # Note that 'federation' mode requires deployment of an additional OAuth proxy
    oauth_mode = os.getenv("LANGFLOW_OAUTH_MODE", "disabled")

    # Set api_base and callback settings depending on value of oauth_mode
    if oauth_mode == 'federation':
        path_to_callback = ''
        path_to_start_flow = '/trustedfederation'
    elif oauth_mode == 'oidc':
        path_to_callback = '/oauth2/callback'
        path_to_start_flow = '/login/oidc'
    else:
        path_to_callback = ''
        path_to_start_flow = ''

    return OAuthPatchSettings(
        # Settings applicable to all oauth modes
        oauth_mode=oauth_mode,
        oauth_path_to_api_base="/api/v1",
        oauth_path_to_start_flow=path_to_start_flow,
        oauth_redirect_uri_base=os.getenv("LANGFLOW_OAUTH_REDIRECT_URI_BASE"),
        oauth_sign_in_button_label=os.getenv("LANGFLOW_OAUTH_SIGN_IN_BUTTON_LABEL", "Sign in with OAuth"),
        oauth_start_flow_port=os.getenv("LANGFLOW_OAUTH_START_FLOW_PORT", "443"),

        # Settings applicable only to OIDC mode
        oidc_authorize_endpoint=os.getenv("LANGFLOW_OIDC_AUTHORIZE_ENDPOINT"),
        oidc_callback_backoff_seconds=float(os.getenv("LANGFLOW_OIDC_CALLBACK_BACKOFF_SECONDS", "1.5")),
        oidc_callback_max_attempts=int(os.getenv("LANGFLOW_OIDC_CALLBACK_MAX_ATTEMPTS", "5")),
        oidc_callback_should_redirect_on_token_exchange_failure=os.getenv(
            "LANGFLOW_OIDC_CALLBACK_SHOULD_REDIRECT_ON_TOKEN_EXCHANGE_FAILURE",
            "False",
        ).lower() == "true",
        oidc_client_id=os.getenv("LANGFLOW_OIDC_CLIENT_ID"),
        oidc_client_secret=os.getenv("LANGFLOW_OIDC_CLIENT_SECRET"),  # Optional for public clients
        oidc_issuer=os.getenv(
            "LANGFLOW_OIDC_ISSUER",
            "https://login.microsoftonline.com/00000000-0000-0000-0000-000000000000/v2.0",
        ),
        oidc_jwks_url=os.getenv(
            "LANGFLOW_OIDC_JWKS_URL",
            "https://login.microsoftonline.com/00000000-0000-0000-0000-000000000000/discovery/v2.0/keys",
        ),
        oidc_path_to_callback=path_to_callback,
        oidc_scope=os.getenv("LANGFLOW_OIDC_SCOPE", "openid profile email"),
        oidc_token_endpoint=os.getenv("LANGFLOW_OIDC_TOKEN_ENDPOINT"),
    )

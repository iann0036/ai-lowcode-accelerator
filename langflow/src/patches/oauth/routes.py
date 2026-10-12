from __future__ import annotations

from fastapi import Request, Response
from fastapi.responses import RedirectResponse
from langflow.api.utils import DbSession
from urllib.parse import urlencode

from .jwt_verify import verify_id_token
from .settings import get_oauth_patch_settings
from .token_exchange import exchange_code_for_token
from .user import set_user_tokens, sync_user


def register_trusted_federation_routes(app):
    patch_settings = get_oauth_patch_settings()
    api_path_to_start_flow = f"{patch_settings.oauth_path_to_api_base}{patch_settings.oauth_path_to_start_flow}"

    @app.get(api_path_to_start_flow)
    async def trusted_federation(request: Request, response: Response, db: DbSession):
        """Called by a trusted proxy that has already authenticated the user."""

        user_email = request.headers.get("X-Forwarded-Email")
        user = await sync_user(db, user_email)
        response = await set_user_tokens(response, user, db)

        redirect_url = patch_settings.oauth_redirect_uri_base
        response.status_code = 302
        response.headers["Location"] = redirect_url
        return f'<head><meta http-equiv="Refresh" content="0; URL={redirect_url}" /></head>'


def register_external_oidc_routes(app):
    patch_settings = get_oauth_patch_settings()
    api_path_to_start_flow = f"{patch_settings.oauth_path_to_api_base}{patch_settings.oauth_path_to_start_flow}"
    api_path_to_callback = f"{patch_settings.oauth_path_to_api_base}{patch_settings.oidc_path_to_callback}"

    @app.get(api_path_to_start_flow)
    async def oidc_start(request: Request):
        """Initiate OIDC flow by redirecting to provider's authorize endpoint."""

        # Build authorization URL
        params = {
            "client_id": patch_settings.oidc_client_id,
            "response_type": "code",
            "redirect_uri": f"{patch_settings.oauth_redirect_uri_base}{api_path_to_callback}",
            "response_mode": "query",
            "scope": patch_settings.oidc_scope,
        }

        # Redirect to provider
        auth_url = f"{patch_settings.oidc_authorize_endpoint}?{urlencode(params)}"
        return RedirectResponse(url=auth_url)

    @app.get(api_path_to_callback)
    async def oidc_callback(
        request: Request,
        response: Response,
        db: DbSession,
        code: str,  # OAuth authorization code from callback
    ):
        """
        OAuth callback endpoint. Exchanges authorization code for ID token,
        validates it using JWK-based verification, and issues Langflow tokens.
        """

        id_token = await exchange_code_for_token(code)
        user_email = verify_id_token(id_token)
        user = await sync_user(db, user_email)
        response = await set_user_tokens(response, user, db)

        redirect_url = f"{request.url.scheme}://{request.url.netloc}/" # Build redirect URL from incoming request
        response.status_code = 302
        response.headers["Location"] = redirect_url
        return f'<head><meta http-equiv="Refresh" content="0; URL={redirect_url}" /></head>'

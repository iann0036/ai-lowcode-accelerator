import json
import time

from fastapi import HTTPException, status
from langflow.logging.logger import logger
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request as URLRequest, urlopen

from .settings import get_oauth_patch_settings


async def exchange_code_for_token(code: str):
    """Exchange the authorization code for an ID token, with retries on failures caused by firewall."""

    patch_settings = get_oauth_patch_settings()
    api_path_to_callback = f"{patch_settings.oauth_path_to_api_base}{patch_settings.oidc_path_to_callback}"

    token_data = {
        "client_id": patch_settings.oidc_client_id,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": f"{patch_settings.oauth_redirect_uri_base}{api_path_to_callback}",
        "scope": patch_settings.oidc_scope,
    }

    if patch_settings.oidc_client_secret:
        token_data["client_secret"] = patch_settings.oidc_client_secret

    for attempt in range(patch_settings.oidc_callback_max_attempts):
        try:
            # Exchange code for tokens
            request = URLRequest(
                patch_settings.oidc_token_endpoint,
                data=urlencode(token_data).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )

            with urlopen(request) as response:
                data = json.loads(response.read().decode("utf-8"))
                id_token = data.get("id_token")

                if not id_token:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Failed to obtain ID token",
                    )

                await logger.ainfo(
                    f"OAuth callback: success on attempt {attempt + 1}/{patch_settings.oidc_callback_max_attempts}"
                )
                return id_token

        # Token exchange failed - sometimes occurs after retries. We're going to need to start the flow again.
        except HTTPError as exc:
            error_body = exc.read().decode("utf-8") if exc.fp else str(exc)
            await logger.awarning(
                f"OAuth callback: token exchange failed on attempt "
                f"{attempt + 1}/{patch_settings.oidc_callback_max_attempts}: {error_body}"
            )

            redirect_uri = f"{patch_settings.oauth_redirect_uri_base}{patch_settings.oidc_path_to_start_flow}"

            # TODO: This has a risk of getting stuck in a redirect loop (or otherwise just take a very long time,
            #       especially since the retry count starts again) if it *keeps* failing. We may wish to set and check
            #       a cookie if this is likely to fail repeatedly.

            if patch_settings.oidc_callback_should_redirect_on_token_exchange_failure:
                await logger.ainfo(f"OAuth callback: redirecting to {redirect_uri} to start again...")
                response.status_code = 302
                response.headers["Location"] = redirect_uri
                return f"""<head>
                    <meta http-equiv="Refresh" content="0; URL={redirect_uri}" />
                </head>"""
            else:
                await logger.aerror(
                    f"OAuth callback: redirecting disabled, advising user to visit {redirect_uri} to start again.")
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=f"OAuth token exchange failed: {error_body}. PLEASE VISIT {redirect_uri} TO TRY AGAIN.",
                )

        # Callback failed - usually due to SSL errors from the firewall. This we can retry.
        except (URLError, Exception) as exc:
            await logger.awarning(
                f"OAuth callback: failed on attempt {attempt + 1}/{patch_settings.oidc_callback_max_attempts}: {exc}"
            )
            if attempt < patch_settings.oidc_callback_max_attempts - 1:
                wait = round(patch_settings.oidc_callback_backoff_seconds ** (attempt + 1))
                await logger.ainfo(f"OAuth callback: retrying in {wait}s...")
                time.sleep(wait)
            else:
                await logger.aerror(
                    f"OAuth callback: all {patch_settings.oidc_callback_max_attempts} attempts failed, "
                    f"advising user to refresh to try again."
                )
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=(
                        f"OAuth callback failed after {patch_settings.oidc_callback_max_attempts} attempts: {exc}. "
                        f"Please refresh to try again."
                    )
                )

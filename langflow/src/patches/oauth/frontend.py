import re

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from .settings import get_oauth_patch_settings


class InjectOAuthScriptMiddleware(BaseHTTPMiddleware):
    """Middleware to inject OAuth login button into the login page HTML."""

    async def dispatch(self, request, call_next):
        patch_settings = get_oauth_patch_settings()
        response = await call_next(request)

        # NOTE: We _could_ target this to just request.url.path = '/login', but when logged out, every page redirects
        #       to the login page without actually re-requesting '/login' - so we should apply this everywhere instead.
        # if request.url.path not in ["/", "/login"]:
        #     return response

        content_type = response.headers.get("content-type", "")
        if "text/html" not in content_type:
            return response

        body = b""
        async for chunk in response.body_iterator:
            body += chunk

        html = body.decode("utf-8")

        if "</head>" in html:
            html = re.sub(
                r'</head>',
                f'''<script
                        src="/patches-static/oauth-login.js"
                        id="oauth-login-script"
                        data-start-flow-port="{patch_settings.oauth_start_flow_port}"
                        data-start-flow-uri="{patch_settings.oauth_path_to_api_base}{patch_settings.oauth_path_to_start_flow}"
                        data-button-label="{patch_settings.oauth_sign_in_button_label}"
                    >
                    </script>
                </head>
                ''',
                html,
                flags=re.IGNORECASE
            )

        headers = dict(response.headers)
        headers.pop("content-length", None) # We modded the body, so let the content-length be recalculated by Starlette
        headers["Cache-Control"] = "no-store"
        headers["Pragma"] = "no-cache"

        return Response(
            content=html,
            status_code=response.status_code,
            headers=headers,
            media_type="text/html",
        )

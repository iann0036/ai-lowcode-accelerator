from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pathlib import Path

from .frontend import InjectOAuthScriptMiddleware
from .routes import register_external_oidc_routes, register_trusted_federation_routes
from .settings import get_oauth_patch_settings

STATIC_DIR = Path(__file__).parent.parent / "static"


# Hook into FastAPI's initialization to register our OAuth routes directly on the app.
def apply_oauth_patch():
    patch_settings = get_oauth_patch_settings()
    _original_init = FastAPI.__init__

    def patched_init(self, *args, **kwargs):
        _original_init(self, *args, **kwargs)

        if not hasattr(self, "_oauth_registered"):

            ## Backend
            if patch_settings.oauth_mode == 'federation': register_trusted_federation_routes(self)
            if patch_settings.oauth_mode == 'oidc': register_external_oidc_routes(self)

            ## Frontend
            self.mount("/patches-static", StaticFiles(directory=str(STATIC_DIR)), name="patches-static")
            self.add_middleware(InjectOAuthScriptMiddleware)

            self._oauth_registered = True

    FastAPI.__init__ = patched_init

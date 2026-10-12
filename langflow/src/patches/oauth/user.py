import secrets
import string

from fastapi import HTTPException, Response, status
from langflow.api.utils import DbSession
from langflow.initial_setup.setup import get_or_create_default_folder
from langflow.services.auth.utils import create_user_tokens, get_password_hash
from langflow.services.database.models.user.crud import get_user_by_username
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_settings_service, get_variable_service

from .settings import get_oauth_patch_settings


async def sync_user(db, user_email):
    """Gets or creates user based on validated email."""

    try:
        user = await get_user_by_username(db, user_email)
    except Exception as exc:
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    if user:
        return user

    # New user, create it
    user = User.model_validate(
        {
            "username": user_email,
            "password": "".join(
                # Random password, won't be used
                secrets.choice(string.ascii_letters + string.digits + string.punctuation)
                for _ in range(16)
            ),
            "optins": {
                "github_starred": True,
                "dialog_dismissed": True,
                "discord_clicked": True,
            },
        },
        from_attributes=True,
    )

    user.password = get_password_hash(user.password)
    user.is_active = True

    db.add(user)
    await db.flush()
    await db.refresh(user)

    # Create default project for user if it doesn't exist
    await get_or_create_default_folder(db, user.id)

    return user


async def set_user_tokens(response: Response, user, db: DbSession):
    """Sets authentication cookies for the user session."""

    patch_settings = get_oauth_patch_settings()
    auth_settings = get_settings_service().auth_settings
    tokens = await create_user_tokens(user_id=user.id, db=db, update_last_login=True)

    response.set_cookie(
        "refresh_token_lf",
        tokens["refresh_token"],
        domain=auth_settings.COOKIE_DOMAIN,
        expires=auth_settings.REFRESH_TOKEN_EXPIRE_SECONDS,
        httponly=auth_settings.REFRESH_HTTPONLY,
        samesite=auth_settings.REFRESH_SAME_SITE,
        secure=auth_settings.REFRESH_SECURE,
    )

    response.set_cookie(
        "access_token_lf",
        tokens["access_token"],
        domain=auth_settings.COOKIE_DOMAIN,
        expires=auth_settings.ACCESS_TOKEN_EXPIRE_SECONDS,
        httponly=auth_settings.ACCESS_HTTPONLY,
        samesite=auth_settings.ACCESS_SAME_SITE,
        secure=auth_settings.ACCESS_SECURE,
    )

    if patch_settings.oauth_mode == 'federation':
        response.set_cookie(
            "apikey_tkn_lflw",
            str(user.store_api_key),
            domain=auth_settings.COOKIE_DOMAIN,
            expires=None,  # Set to None to make it a session cookie
            httponly=auth_settings.ACCESS_HTTPONLY,
            samesite=auth_settings.ACCESS_SAME_SITE,
            secure=auth_settings.ACCESS_SECURE,
        )

    await get_variable_service().initialize_user_variables(user.id, db)
    return response

import jwt

from fastapi import HTTPException, status
from jwt import PyJWKClient

from .settings import get_oauth_patch_settings


def verify_id_token(id_token: str):
    """Verify the ID token using the JWKS endpoint and return the verified user's email."""

    patch_settings = get_oauth_patch_settings()
    expected_audience = patch_settings.oidc_client_id
    expected_issuer = patch_settings.oidc_issuer

    try:
        jwks_client = PyJWKClient(patch_settings.oidc_jwks_url, cache_keys=True)
        signing_key = jwks_client.get_signing_key_from_jwt(id_token)

        payload = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=expected_audience,
            issuer=expected_issuer,
            options={
                "verify_aud": True,
                "verify_exp": True,
                "verify_iss": True,
                "verify_signature": True,
            },
        )
    except jwt.InvalidTokenError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token"
        )

    # Extract email from verified token payload
    user_email = payload.get("email") or payload.get("preferred_username") or payload.get("upn")

    if not user_email:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email not found in token",
        )

    return user_email

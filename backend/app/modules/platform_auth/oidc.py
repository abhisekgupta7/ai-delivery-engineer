import os
from functools import lru_cache

import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWTError

from app.modules.platform_auth.schemas import AuthenticatedPrincipal


class OIDCConfigurationError(RuntimeError):
    pass


class InvalidOIDCToken(ValueError):
    pass


def _oidc_settings() -> tuple[str, str, str]:
    issuer = os.getenv("OIDC_ISSUER", "").strip()
    audience = os.getenv("OIDC_AUDIENCE", "").strip()
    jwks_url = os.getenv("OIDC_JWKS_URL", "").strip()
    if not issuer or not audience or not jwks_url:
        raise OIDCConfigurationError(
            "OIDC_ISSUER, OIDC_AUDIENCE and OIDC_JWKS_URL are required."
        )
    return issuer, audience, jwks_url


@lru_cache(maxsize=8)
def _jwks_client(jwks_url: str) -> PyJWKClient:
    return PyJWKClient(
        jwks_url,
        cache_keys=True,
        cache_jwk_set=True,
        lifespan=300,
        timeout=5,
    )


def validate_bearer_token(authorization: str | None) -> AuthenticatedPrincipal:
    if not authorization:
        raise InvalidOIDCToken("Bearer authentication is required.")
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.casefold() != "bearer" or not token.strip():
        raise InvalidOIDCToken("Bearer authentication is required.")

    issuer, audience, jwks_url = _oidc_settings()
    try:
        signing_key = _jwks_client(jwks_url).get_signing_key_from_jwt(
            token.strip()
        )
        claims = jwt.decode(
            token.strip(),
            signing_key.key,
            algorithms=["RS256", "ES256", "PS256"],
            audience=audience,
            issuer=issuer,
            options={
                "require": ["exp", "iss", "aud", "sub"],
                "verify_signature": True,
            },
            leeway=30,
        )
        return AuthenticatedPrincipal(
            issuer=claims["iss"],
            subject=claims["sub"],
            expires_at=claims["exp"],
        )
    except (PyJWTError, KeyError, TypeError, ValueError) as exc:
        raise InvalidOIDCToken("Bearer token is invalid or expired.") from exc
    except OSError as exc:
        raise OIDCConfigurationError(
            "OIDC signing keys are temporarily unavailable."
        ) from exc

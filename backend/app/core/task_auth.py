from __future__ import annotations

import hmac
from typing import Any

import jwt

from app.core.config import Settings
from app.core.errors import AuthorizationError
from app.core.security import decode_rs256_with_jwks

_GOOGLE_OIDC_ISSUERS = ("https://accounts.google.com", "accounts.google.com")


async def verify_cloud_tasks_oidc_token(token: str, settings: Settings) -> dict[str, Any]:
    """Verify an internal Cloud Tasks OIDC bearer token against configured invoker identity."""

    if (
        not settings.enable_worker_receiver
        or settings.task_oidc_audience is None
        or settings.task_invoker_email is None
    ):
        raise AuthorizationError("Internal worker task receiver is not enabled.")

    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise AuthorizationError("The task OIDC token header is malformed.") from exc

    if header.get("alg") != "RS256":
        raise AuthorizationError("The task OIDC token must use RS256 signing.")

    payload = await decode_rs256_with_jwks(
        token,
        header=header,
        jwks_url=settings.task_oidc_jwks_url,
        audience=settings.task_oidc_audience,
        issuers=_GOOGLE_OIDC_ISSUERS,
        leeway_seconds=settings.jwt_clock_skew_seconds,
        require_claims=["exp", "iat", "aud", "iss", "email"],
    )

    email = payload.get("email")
    email_verified = payload.get("email_verified")
    if email_verified is not True or not isinstance(email, str):
        raise AuthorizationError("The task OIDC token is missing a verified service account email.")
    if not hmac.compare_digest(email.strip().lower(), settings.task_invoker_email.strip().lower()):
        raise AuthorizationError("The task OIDC service account identity is not authorized.")
    return payload

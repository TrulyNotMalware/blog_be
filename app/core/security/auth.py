import hmac
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Annotated, Any, Literal
from uuid import uuid4

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config.config import JWT_ALGORITHM, loader
from app.core.exception.error_base import Forbidden, Unauthorized
from app.core.security import keys

_bearer_scheme = HTTPBearer(auto_error=False)

TokenType = Literal["access", "refresh"]


def _password_fingerprint() -> str:
    """Ends every session when the password changes. Kept out of the database, where
    a process still configured with the old password could undo the change."""
    return sha256(loader.config.ADMIN_PASSWORD_HASH.encode()).hexdigest()[:16]


def _issue(
    subject: str, token_version: int, *, kind: TokenType, ttl_minutes: int
) -> tuple[str, str]:
    cfg = loader.config
    now = datetime.now(tz=UTC)
    jti = uuid4().hex
    payload: dict[str, Any] = {
        "sub": subject,
        "iss": cfg.JWT_ISSUER,
        "aud": cfg.JWT_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl_minutes)).timestamp()),
        "tv": token_version,
        "pwv": _password_fingerprint(),
        "typ": kind,
        "jti": jti,
    }
    token = jwt.encode(
        payload,
        keys.private_key(),
        algorithm=JWT_ALGORITHM,
        headers={"kid": cfg.JWT_KID},
    )
    return token, jti


def issue_access_token(subject: str, token_version: int) -> str:
    token, _ = _issue(
        subject,
        token_version,
        kind="access",
        ttl_minutes=loader.config.JWT_ACCESS_EXPIRE_MINUTES,
    )
    return token


def issue_refresh_token(subject: str, token_version: int) -> tuple[str, str]:
    return _issue(
        subject,
        token_version,
        kind="refresh",
        ttl_minutes=loader.config.JWT_REFRESH_EXPIRE_MINUTES,
    )


def decode_token(token: str) -> dict[str, Any]:
    cfg = loader.config
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            keys.public_key(),
            algorithms=[JWT_ALGORITHM],
            issuer=cfg.JWT_ISSUER,
            audience=cfg.JWT_AUDIENCE,
            # PyJWT accepts a token without `exp` as valid forever.
            options={"require": ["exp", "iat", "sub", "pwv"]},
        )
    except jwt.PyJWTError as e:
        raise Unauthorized("Invalid or expired token") from e
    pwv = payload["pwv"]
    if not isinstance(pwv, str) or not hmac.compare_digest(
        pwv.encode(), _password_fingerprint().encode()
    ):
        raise Unauthorized("Token has been revoked")
    return payload


async def _verify_subject(payload: dict[str, Any], expected_type: TokenType) -> str:
    from app.admin.infrastructure.repository import get_admin
    from app.core.db.session import session

    subject = payload.get("sub")
    if not isinstance(subject, str) or subject != loader.config.ADMIN_USERNAME:
        raise Forbidden()
    if payload.get("typ") != expected_type:
        raise Unauthorized("Wrong token type")
    token_version = payload.get("tv")
    if not isinstance(token_version, int):
        raise Unauthorized("Token missing version claim")
    try:
        admin = await get_admin(subject)
        if admin is None or admin.token_version != token_version:
            raise Unauthorized("Token has been revoked")
    finally:
        # The read above autobegins a transaction. Left open, the endpoint's
        # @Transactional() joins it and nothing ever commits.
        if session().in_transaction():
            await session.rollback()
    return subject


async def require_admin(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
) -> str:
    """The gateway's `X-User-ID` is not an identity here: it does not say which issuer
    vouched for the subject, and any caller holding the hop secret can set it."""
    if creds is None:
        raise Unauthorized()
    payload = decode_token(creds.credentials)
    return await _verify_subject(payload, expected_type="access")


def verify_refresh_token(token: str) -> tuple[str, int, str]:
    """No DB access: the caller must check token_version and the jti in its own
    transaction."""
    payload = decode_token(token)
    subject = payload.get("sub")
    if not isinstance(subject, str) or subject != loader.config.ADMIN_USERNAME:
        raise Forbidden()
    if payload.get("typ") != "refresh":
        raise Unauthorized("Wrong token type")
    tv = payload.get("tv")
    if not isinstance(tv, int):
        raise Unauthorized("Token missing version claim")
    jti = payload.get("jti")
    if not isinstance(jti, str):
        raise Unauthorized("Token missing id claim")
    return subject, tv, jti

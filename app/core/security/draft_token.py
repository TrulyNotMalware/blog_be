import hmac
from hashlib import sha256

from fastapi import Request
from starlette.datastructures import Headers

from app.core.config.config import loader
from app.core.exception.error_base import Unauthorized


def verify_draft_token(headers: Headers) -> None:
    scheme, _, credentials = headers.get("Authorization", "").partition(" ")
    bearer = credentials if scheme.lower() == "bearer" else ""
    token = headers.get("X-Auth-Token") or bearer
    digest = sha256(token.encode()).hexdigest()
    if not token or not hmac.compare_digest(digest, loader.config.DRAFT_TOKEN_SHA256):
        raise Unauthorized()


async def require_draft_token(request: Request) -> None:
    verify_draft_token(request.headers)

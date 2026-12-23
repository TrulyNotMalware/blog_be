from __future__ import annotations

import jwt
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from api.root_router import root_router
from app.core.security.auth import issue_access_token
from tests.conftest import TEST_RSA_KID


def _make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(root_router)
    return app


@pytest.mark.asyncio
async def test_jwks_endpoint_returns_signing_public_key() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=_make_app()), base_url="http://t"
    ) as c:
        r = await c.get("/.well-known/jwks.json")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body.get("keys"), list)
    assert len(body["keys"]) == 1
    jwk = body["keys"][0]
    assert jwk["kty"] == "RSA"
    assert jwk["alg"] == "RS256"
    assert jwk["use"] == "sig"
    assert jwk["kid"] == TEST_RSA_KID
    assert jwk["n"]
    assert jwk["e"]


@pytest.mark.asyncio
async def test_jwks_published_key_can_verify_issued_token() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=_make_app()), base_url="http://t"
    ) as c:
        r = await c.get("/.well-known/jwks.json")
    assert r.status_code == 200
    jwk = r.json()["keys"][0]

    token = issue_access_token(subject="admin", token_version=1)

    # Like an external verifier: only the JWKS payload, never keys.public_key().
    pubkey = jwt.PyJWK.from_dict(jwk).key
    decoded = jwt.decode(
        token,
        pubkey,
        algorithms=["RS256"],
        issuer="blog-be",
        audience="blog-be",
    )
    assert decoded["sub"] == "admin"
    assert decoded["typ"] == "access"
    assert decoded["aud"] == "blog-be"

    header = jwt.get_unverified_header(token)
    assert header["kid"] == jwk["kid"]


@pytest.mark.asyncio
async def test_external_verifier_rejects_wrong_audience() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=_make_app()), base_url="http://t"
    ) as c:
        r = await c.get("/.well-known/jwks.json")
    jwk = r.json()["keys"][0]
    pubkey = jwt.PyJWK.from_dict(jwk).key

    token = issue_access_token(subject="admin", token_version=1)

    with pytest.raises(jwt.InvalidAudienceError):
        jwt.decode(
            token,
            pubkey,
            algorithms=["RS256"],
            issuer="blog-be",
            audience="file-be",
        )

from collections.abc import AsyncIterator
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from starlette.middleware import Middleware

from api.root_router import root_router
from app.core.config.config import JWT_ALGORITHM, loader
from app.core.exception.error_base import CustomException
from app.core.exception.exception_handlers import custom_exception_handler
from app.core.fastapi.middlewares.sqlalchemy import SQLAlchemyMiddleware
from app.server import GatewaySharedSecretMiddleware
from tests.conftest import TEST_RSA_KID, TEST_RSA_PRIVATE_PEM

HOP_SECRET = "integration-hop-secret-of-32-chars-or-more"


@pytest.fixture
async def prod_client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    monkeypatch.setattr(loader.config, "ENV", "prod")
    application = FastAPI(
        middleware=[
            Middleware(GatewaySharedSecretMiddleware, expected_secret=HOP_SECRET),
            Middleware(SQLAlchemyMiddleware),
        ],
    )
    application.include_router(root_router)
    application.add_exception_handler(CustomException, custom_exception_handler)

    async with AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://test",
        headers={"X-Gateway-Auth": HOP_SECRET},
    ) as c:
        yield c


async def _login(client: AsyncClient) -> tuple[str, str]:
    r = await client.post(
        "/v1/auth/login",
        json={"username": "admin", "password": "test-admin-pw"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    return body["accessToken"], body["refreshToken"]


async def _admin_posts(client: AsyncClient, token: str) -> Response:
    return await client.get(
        "/v1/admin/posts", headers={"Authorization": f"Bearer {token}"}
    )


def _claims(token: str) -> dict[str, Any]:
    return jwt.decode(token, options={"verify_signature": False})


def _sign(claims: dict[str, Any], key: rsa.RSAPrivateKey | str) -> str:
    return jwt.encode(
        claims, key, algorithm=JWT_ALGORITHM, headers={"kid": TEST_RSA_KID}
    )


def _assert_unauthorized(r: Response) -> None:
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "UNAUTHORIZED"


async def test_x_user_id_without_bearer_is_rejected(prod_client: AsyncClient) -> None:
    r = await prod_client.get("/v1/admin/posts", headers={"X-User-ID": "admin"})
    _assert_unauthorized(r)


async def test_access_token_is_accepted(prod_client: AsyncClient) -> None:
    access, _ = await _login(prod_client)
    assert (await _admin_posts(prod_client, access)).status_code == 200


async def test_refresh_token_is_rejected_as_bearer(prod_client: AsyncClient) -> None:
    _, refresh = await _login(prod_client)
    _assert_unauthorized(await _admin_posts(prod_client, refresh))


async def test_logout_revokes_access_token_immediately(
    prod_client: AsyncClient,
) -> None:
    access, _ = await _login(prod_client)
    r = await prod_client.post(
        "/v1/auth/logout", headers={"Authorization": f"Bearer {access}"}
    )
    assert r.status_code == 200
    _assert_unauthorized(await _admin_posts(prod_client, access))


async def test_token_signed_by_another_key_is_rejected(
    prod_client: AsyncClient,
) -> None:
    access, _ = await _login(prod_client)
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = _sign(_claims(access), other_key)
    _assert_unauthorized(await _admin_posts(prod_client, forged))


async def test_token_from_another_issuer_is_rejected(prod_client: AsyncClient) -> None:
    access, _ = await _login(prod_client)
    claims = _claims(access)

    same_issuer = _sign(claims, TEST_RSA_PRIVATE_PEM)
    assert (await _admin_posts(prod_client, same_issuer)).status_code == 200

    other_issuer = _sign(claims | {"iss": "file-be"}, TEST_RSA_PRIVATE_PEM)
    _assert_unauthorized(await _admin_posts(prod_client, other_issuer))

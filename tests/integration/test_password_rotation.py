from typing import Any

import jwt
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select, text, update

from app.admin.domain.entity import Admin
from app.admin.domain.refresh_token import RefreshToken
from app.core.config.config import JWT_ALGORITHM, loader
from app.core.db.session import session
from app.core.db.standalone_session import standalone_session
from app.core.security.password import hash_password
from tests.conftest import TEST_RSA_KID, TEST_RSA_PRIVATE_PEM
from tests.integration.conftest import TEST_ADMIN_PASSWORD
from tests.integration.draft_app import running_app

NEW_PASSWORD = "new-admin-pw"


@pytest.fixture(scope="module")
def new_hash() -> str:
    return hash_password(NEW_PASSWORD)


def _configure_hash(monkeypatch: pytest.MonkeyPatch, password_hash: str) -> None:
    monkeypatch.setattr(loader.config, "ADMIN_PASSWORD_HASH", password_hash)


async def _login(
    client: AsyncClient, password: str = TEST_ADMIN_PASSWORD
) -> tuple[str, str]:
    r = await client.post(
        "/v1/auth/login", json={"username": "admin", "password": password}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    return body["accessToken"], body["refreshToken"]


async def _admin_posts(client: AsyncClient, token: str) -> Response:
    return await client.get(
        "/v1/admin/posts", headers={"Authorization": f"Bearer {token}"}
    )


async def _refresh(client: AsyncClient, token: str) -> Response:
    return await client.post("/v1/auth/refresh", json={"refreshToken": token})


def _resign(token: str, *, without: str | None = None) -> str:
    claims: dict[str, Any] = jwt.decode(token, options={"verify_signature": False})
    if without is not None:
        del claims[without]
    return jwt.encode(
        claims,
        TEST_RSA_PRIVATE_PEM,
        algorithm=JWT_ALGORITHM,
        headers={"kid": TEST_RSA_KID},
    )


def _assert_unauthorized(r: Response) -> None:
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "UNAUTHORIZED"


@standalone_session
async def _refresh_token_statuses() -> list[str]:
    return list((await session.scalars(select(RefreshToken.status))).all())


@standalone_session
async def _admin_row() -> tuple[Any, ...]:
    # Postgres sets xmin on every UPDATE, even one that changes no value.
    row = (await session.execute(text("SELECT xmin::text, * FROM admins"))).one()
    return tuple(row)


@standalone_session
async def _store_hash(password_hash: str) -> None:
    await session.execute(update(Admin).values(password_hash=password_hash))
    await session.commit()


@pytest.mark.parametrize("cleared", [False, True], ids=["changed", "cleared"])
async def test_access_token_ends_with_the_password_it_was_issued_under(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    new_hash: str,
    cleared: bool,
) -> None:
    access, _ = await _login(client)
    _configure_hash(monkeypatch, "" if cleared else new_hash)
    _assert_unauthorized(await _admin_posts(client, access))


async def test_refresh_token_ends_with_the_password_it_was_issued_under(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, new_hash: str
) -> None:
    _, refresh = await _login(client)
    _configure_hash(monkeypatch, new_hash)
    _assert_unauthorized(await _refresh(client, refresh))
    assert await _refresh_token_statuses() == ["active"]


async def test_tokens_work_while_the_password_is_unchanged(
    client: AsyncClient,
) -> None:
    access, refresh = await _login(client)
    assert (await _admin_posts(client, access)).status_code == 200

    refreshed = await _refresh(client, refresh)
    assert refreshed.status_code == 200
    new_access = refreshed.json()["accessToken"]
    assert (await _admin_posts(client, new_access)).status_code == 200


async def test_token_without_the_password_claim_is_rejected(
    client: AsyncClient,
) -> None:
    access, refresh = await _login(client)
    _assert_unauthorized(await _admin_posts(client, _resign(access, without="pwv")))
    _assert_unauthorized(await _refresh(client, _resign(refresh, without="pwv")))
    assert await _refresh_token_statuses() == ["active"]

    assert (await _admin_posts(client, _resign(access))).status_code == 200
    assert (await _refresh(client, _resign(refresh))).status_code == 200


async def test_old_and_new_processes_reject_each_others_tokens(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    new_hash: str,
) -> None:
    old_hash = loader.config.ADMIN_PASSWORD_HASH
    before = await _admin_row()
    old_access, old_refresh = await _login(client)
    assert (await _refresh(client, old_refresh)).status_code == 200

    _configure_hash(monkeypatch, new_hash)
    new_access, new_refresh = await _login(client, NEW_PASSWORD)
    old_password = await client.post(
        "/v1/auth/login", json={"username": "admin", "password": TEST_ADMIN_PASSWORD}
    )
    _assert_unauthorized(old_password)
    # Replaying a rotated token normally ends every session; an old one must not.
    _assert_unauthorized(await _refresh(client, old_refresh))
    assert (await _admin_posts(client, new_access)).status_code == 200

    _configure_hash(monkeypatch, old_hash)
    _assert_unauthorized(await _admin_posts(client, new_access))
    _assert_unauthorized(await _refresh(client, new_refresh))
    assert (await _admin_posts(client, old_access)).status_code == 200

    assert await _admin_row() == before


async def test_startup_does_not_write_to_admins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _store_hash("hash-stored-by-another-process")
    before = await _admin_row()
    async with running_app(monkeypatch) as client:
        await _login(client)
    assert await _admin_row() == before

import json
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.server import init_app

_POST = {
    "id": "nul",
    "title": "t",
    "excerpt": "e",
    "date": "2026-05-01",
    "readTime": "1",
    "kind": "note",
}


@pytest.fixture
async def app_client() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=init_app()), base_url="http://test"
    ) as c:
        yield c


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/v1/posts/%00", None),
        ("GET", "/v1/posts/a%00b/nav", None),
        ("GET", "/v1/posts?tag=%00", None),
        ("GET", "/v1/posts?tag=%00&tag=ok", None),
        ("GET", "/v1/search?q=%00", None),
        ("GET", "/v1/tags/%00", None),
        ("GET", "/v1/admin/posts/%00", None),
        ("GET", "/v1/admin/posts?tag=%00", None),
        ("DELETE", "/v1/posts/%00", None),
        ("POST", "/v1/posts/%00/publish", None),
        ("POST", "/v1/posts", _POST | {"title": "a\0b"}),
        ("POST", "/v1/posts", _POST | {"tags": ["a\0b"]}),
        ("PATCH", "/v1/posts/any", {"excerpt": "\0"}),
        ("PUT", "/v1/content/about", {"content": {"a": [{"b": "\0"}]}}),
        ("PUT", "/v1/content/about", {"content": {"a\0": 1}}),
        ("PUT", "/v1/content/about", {"content": {"a": [[[{"b": [1, ["\0"]]}]]]}}),
        ("POST", "/v1/posts", _POST | {"title": "\\\0"}),
    ],
)
async def test_nul_is_422(
    app_client: AsyncClient,
    auth_headers: dict[str, str],
    method: str,
    path: str,
    body: dict[str, object] | None,
) -> None:
    r = await app_client.request(method, path, json=body, headers=auth_headers)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-le", "utf-32"])
async def test_nul_is_422_in_every_encoding_json_accepts(
    app_client: AsyncClient, auth_headers: dict[str, str], encoding: str
) -> None:
    r = await app_client.post(
        "/v1/posts",
        content=json.dumps(_POST | {"title": "a\0b"}).encode(encoding),
        headers=auth_headers | {"Content-Type": "application/json"},
    )
    assert r.status_code == 422
    assert r.json()["error"]["message"] == "NUL characters are not allowed"


@pytest.mark.parametrize(
    "content",
    [r"JSON writes NUL as \u0000, URLs as %00", r"\\u0000", "u0000"],
)
async def test_text_about_nul_is_still_accepted(
    app_client: AsyncClient, auth_headers: dict[str, str], content: str
) -> None:
    r = await app_client.post(
        "/v1/posts", json=_POST | {"content": content}, headers=auth_headers
    )
    assert r.status_code == 201
    stored = await app_client.get("/v1/admin/posts/nul", headers=auth_headers)
    assert stored.json()["content"] == content


@pytest.mark.parametrize(
    ("path", "body", "parses"),
    [
        ("/v1/auth/login", {"username": "admin", "password": "wrong"}, 1),
        ("/v1/auth/logout", [0, 0], 0),
    ],
)
async def test_nul_check_adds_no_json_parse(
    app_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    body: object,
    parses: int,
) -> None:
    raw = json.dumps(body).encode()
    parsed: list[object] = []
    loads = json.loads

    def _spy(data: str | bytes) -> object:
        parsed.append(data)
        return loads(data)

    with monkeypatch.context() as patch:
        patch.setattr(json, "loads", _spy)
        r = await app_client.post(
            path, content=raw, headers={"Content-Type": "application/json"}
        )
    assert r.status_code == 401
    assert parsed == [raw] * parses


async def test_requests_without_a_json_body_still_work(
    app_client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    r = await app_client.post("/v1/auth/logout", headers=auth_headers)
    assert r.status_code == 200
    r = await app_client.post("/v1/auth/logout", content=b"[" * 200_000)
    assert r.status_code == 401
    r = await app_client.post(
        "/v1/auth/login",
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422

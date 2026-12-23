import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config.config import loader
from app.post.domain.entity import Post
from app.server import init_app
from app.tag.domain.entity import Tag
from tests.integration.draft_app import (
    DRAFT_HEADERS,
    DRAFT_TOKEN,
    DRAFTS_PATH,
    MCP_PATH,
    count_posts,
    enable_drafts,
    running_app,
)

_Insert = Callable[..., Awaitable[None]]
_MakePost = Callable[..., Post]

_DRAFT = {"title": "Hello World", "content": "# Hi\n\nbody", "excerpt": "short"}
_HOP_SECRET = "integration-hop-secret-of-32-chars-or-more"


@pytest.fixture
async def drafts(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    enable_drafts(monkeypatch)
    async with AsyncClient(
        transport=ASGITransport(app=init_app()), base_url="http://test"
    ) as c:
        yield c


async def test_draft_is_stored_for_review_and_not_public(
    drafts: AsyncClient, auth_headers: dict[str, str]
) -> None:
    r = await drafts.post(DRAFTS_PATH, json=_DRAFT, headers=DRAFT_HEADERS)
    assert r.status_code == 201, r.text
    body = r.json()
    post_id = body.pop("id")
    assert body == {"status": "draft", "reviewPath": "/admin/drafts"}
    assert post_id.startswith("hello-world-")

    assert (await drafts.get(f"/v1/posts/{post_id}")).status_code == 404
    assert (await drafts.get("/v1/posts")).json()["total"] == 0
    assert (await drafts.get("/v1/search?q=Hello")).json()["total"] == 0

    listed = await drafts.get("/v1/admin/posts?status=draft", headers=auth_headers)
    (item,) = listed.json()["items"]
    assert item["id"] == post_id
    assert item["title"] == _DRAFT["title"]
    assert item["content"] == _DRAFT["content"]
    assert item["excerpt"] == _DRAFT["excerpt"]
    assert item["featured"] is False


async def test_same_title_never_overwrites(drafts: AsyncClient) -> None:
    ids = {
        (await drafts.post(DRAFTS_PATH, json=_DRAFT, headers=DRAFT_HEADERS)).json()[
            "id"
        ]
        for _ in range(2)
    }
    assert len(ids) == 2
    assert await count_posts() == 2


@pytest.mark.parametrize("title", ["가" * 200, "!!!"], ids=["long-korean", "no-slug"])
async def test_any_title_gets_a_usable_id(
    drafts: AsyncClient, auth_headers: dict[str, str], title: str
) -> None:
    r = await drafts.post(
        DRAFTS_PATH, json=_DRAFT | {"title": title}, headers=DRAFT_HEADERS
    )
    assert r.status_code == 201, r.text
    post_id = r.json()["id"]
    assert len(post_id) < 80
    detail = await drafts.get(f"/v1/admin/posts/{post_id}", headers=auth_headers)
    assert detail.json()["title"] == title


async def test_bearer_header_works(drafts: AsyncClient) -> None:
    r = await drafts.post(
        DRAFTS_PATH, json=_DRAFT, headers={"Authorization": f"Bearer {DRAFT_TOKEN}"}
    )
    assert r.status_code == 201


@pytest.mark.parametrize("path", [DRAFTS_PATH, MCP_PATH])
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Auth-Token": ""},
        {"X-Auth-Token": "wrong"},
        {"X-Auth-Token": "토큰".encode()},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Bearer "},
        {"Authorization": f"Basic {DRAFT_TOKEN}"},
    ],
    ids=["none", "empty", "wrong", "non-ascii", "bearer", "bearer-empty", "basic"],
)
async def test_bad_token_is_401(
    drafts: AsyncClient, path: str, headers: dict[str, str | bytes]
) -> None:
    r = await drafts.post(path, json=_DRAFT, headers=headers)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "UNAUTHORIZED"
    assert await count_posts() == 0


@pytest.mark.parametrize("path", [DRAFTS_PATH, MCP_PATH])
async def test_admin_jwt_is_rejected(
    drafts: AsyncClient, admin_token: str, path: str
) -> None:
    for headers in (
        {"Authorization": f"Bearer {admin_token}"},
        {"X-Auth-Token": admin_token},
    ):
        r = await drafts.post(path, json=_DRAFT, headers=headers)
        assert r.status_code == 401


async def test_draft_token_is_rejected_on_admin_endpoints(drafts: AsyncClient) -> None:
    headers = DRAFT_HEADERS | {"Authorization": f"Bearer {DRAFT_TOKEN}"}
    post_id = (await drafts.post(DRAFTS_PATH, json=_DRAFT, headers=headers)).json()[
        "id"
    ]
    for method, path in (
        ("GET", "/v1/admin/posts"),
        ("GET", f"/v1/admin/posts/{post_id}"),
        ("POST", f"/v1/posts/{post_id}/publish"),
        ("DELETE", f"/v1/posts/{post_id}"),
    ):
        r = await drafts.request(method, path, headers=headers)
        assert r.status_code == 401, (method, path)
    assert await count_posts() == 1


@pytest.mark.parametrize(
    "extra",
    [
        {"status": "published"},
        {"status": "draft"},
        {"featured": True},
        {"date": "2020-01-01"},
        {"id": "my-id"},
        {"title": ""},
        {"title": "x" * 201},
        {"content": "x" * 200_001},
        {"excerpt": "x" * 501},
        {"tags": ["t"] * 11},
        {"tags": ["x" * 51]},
        {"kind": "other"},
    ],
    ids=lambda extra: "-".join(extra),
)
async def test_invalid_draft_is_422_and_not_stored(
    drafts: AsyncClient, extra: dict[str, object]
) -> None:
    r = await drafts.post(DRAFTS_PATH, json=_DRAFT | extra, headers=DRAFT_HEADERS)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert await count_posts() == 0


async def test_draft_at_the_limits_is_accepted(drafts: AsyncClient) -> None:
    payload = {"title": "x" * 200, "content": "x" * 200_000, "excerpt": "x" * 500}
    r = await drafts.post(DRAFTS_PATH, json=payload, headers=DRAFT_HEADERS)
    assert r.status_code == 201


async def test_only_existing_tags_are_accepted(
    drafts: AsyncClient, auth_headers: dict[str, str], insert: _Insert
) -> None:
    await insert(Tag(name="python"))

    r = await drafts.post(
        DRAFTS_PATH, json=_DRAFT | {"tags": ["Python"]}, headers=DRAFT_HEADERS
    )
    assert r.status_code == 201
    listed = await drafts.get("/v1/admin/posts", headers=auth_headers)
    assert listed.json()["items"][0]["tags"] == ["python"]

    r = await drafts.post(
        DRAFTS_PATH, json=_DRAFT | {"tags": ["python", "Spam"]}, headers=DRAFT_HEADERS
    )
    assert r.status_code == 422
    assert "spam" in r.json()["error"]["message"]
    assert await count_posts() == 1
    tags = (await drafts.get("/v1/tags")).json()
    assert tags == [{"name": "python", "count": 0}]


async def test_cap_counts_only_drafts(
    drafts: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    insert: _Insert,
    make_post: _MakePost,
) -> None:
    monkeypatch.setattr(loader.config, "DRAFT_MAX_PENDING", 1)
    await insert(make_post(id="live", status="published"))

    first = await drafts.post(DRAFTS_PATH, json=_DRAFT, headers=DRAFT_HEADERS)
    assert first.status_code == 201
    second = await drafts.post(DRAFTS_PATH, json=_DRAFT, headers=DRAFT_HEADERS)
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "DRAFT_LIMIT_REACHED"
    assert await count_posts() == 2


async def test_concurrent_submissions_cannot_exceed_the_cap(
    drafts: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loader.config, "DRAFT_MAX_PENDING", 2)
    responses = await asyncio.gather(
        *(
            drafts.post(DRAFTS_PATH, json=_DRAFT, headers=DRAFT_HEADERS)
            for _ in range(6)
        )
    )
    assert sorted(r.status_code for r in responses) == [201, 201, 429, 429, 429, 429]
    assert await count_posts() == 2


@pytest.mark.parametrize("path", [DRAFTS_PATH, MCP_PATH])
async def test_paths_do_not_exist_without_a_configured_hash(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(loader.config, "DRAFT_TOKEN_SHA256", "")
    async with running_app(monkeypatch) as c:
        r = await c.post(path, json=_DRAFT, headers=DRAFT_HEADERS)
    assert r.status_code == 404


@pytest.mark.parametrize("path", [DRAFTS_PATH, MCP_PATH])
async def test_prod_requires_the_gateway_hop(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    enable_drafts(monkeypatch)
    monkeypatch.setattr(loader.config, "ENV", "prod")
    monkeypatch.setattr(loader.config, "GATEWAY_SHARED_SECRET", _HOP_SECRET)
    hop = {"X-Gateway-Auth": _HOP_SECRET}
    async with running_app(monkeypatch) as c:
        direct = await c.post(path, json=_DRAFT, headers=DRAFT_HEADERS)
        assert direct.status_code == 401
        assert direct.json()["error"]["code"] == "GATEWAY_HOP_MISSING"
        assert await count_posts() == 0

        no_token = await c.post(path, json=_DRAFT, headers=hop)
        assert no_token.status_code == 401
        assert no_token.json()["error"]["code"] == "UNAUTHORIZED"

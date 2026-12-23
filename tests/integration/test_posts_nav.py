import datetime as dt
from collections.abc import Awaitable, Callable

from httpx import AsyncClient

from app.post.domain.entity import Post

_Insert = Callable[..., Awaitable[None]]
_MakePost = Callable[..., Post]


async def test_nav_first_post_has_no_next(
    client: AsyncClient,
    insert: _Insert,
    make_post: _MakePost,
) -> None:
    await insert(
        make_post(id="old", date=dt.date(2026, 1, 1)),
        make_post(id="new", date=dt.date(2026, 3, 1)),
    )
    r = await client.get("/v1/posts/new/nav")
    assert r.status_code == 200
    body = r.json()
    assert body["next"] is None
    assert body["prev"]["id"] == "old"


async def test_nav_last_post_has_no_prev(
    client: AsyncClient,
    insert: _Insert,
    make_post: _MakePost,
) -> None:
    await insert(
        make_post(id="old", date=dt.date(2026, 1, 1)),
        make_post(id="new", date=dt.date(2026, 3, 1)),
    )
    r = await client.get("/v1/posts/old/nav")
    assert r.status_code == 200
    body = r.json()
    assert body["prev"] is None
    assert body["next"]["id"] == "new"


async def test_nav_middle_post_has_both(
    client: AsyncClient,
    insert: _Insert,
    make_post: _MakePost,
) -> None:
    await insert(
        make_post(id="a", date=dt.date(2026, 1, 1)),
        make_post(id="b", date=dt.date(2026, 2, 1)),
        make_post(id="c", date=dt.date(2026, 3, 1)),
    )
    r = await client.get("/v1/posts/b/nav")
    assert r.status_code == 200
    body = r.json()
    assert body["prev"]["id"] == "a"
    assert body["next"]["id"] == "c"


async def test_nav_same_date_follows_list_order(
    client: AsyncClient,
    insert: _Insert,
    make_post: _MakePost,
) -> None:
    """The list is ordered by id here (a, b, c), so b's older neighbour (prev) is c."""
    day = dt.date(2026, 1, 1)
    await insert(
        make_post(id="a", date=day),
        make_post(id="b", date=day),
        make_post(id="c", date=day),
    )
    r = await client.get("/v1/posts/b/nav")
    assert r.status_code == 200
    body = r.json()
    assert body["prev"]["id"] == "c"
    assert body["next"]["id"] == "a"


async def test_nav_draft_returns_404(
    client: AsyncClient,
    insert: _Insert,
    make_post: _MakePost,
) -> None:
    await insert(make_post(id="dft", status="draft"))
    r = await client.get("/v1/posts/dft/nav")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "POST_NOT_FOUND"


async def test_nav_nonexistent_returns_404(client: AsyncClient) -> None:
    r = await client.get("/v1/posts/no-such-post/nav")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "POST_NOT_FOUND"


async def test_nav_response_shape(
    client: AsyncClient,
    insert: _Insert,
    make_post: _MakePost,
) -> None:
    await insert(
        make_post(id="a", date=dt.date(2026, 1, 1)),
        make_post(id="b", date=dt.date(2026, 2, 1)),
    )
    r = await client.get("/v1/posts/b/nav")
    assert r.status_code == 200
    prev = r.json()["prev"]
    assert "id" in prev
    assert "title" in prev
    assert "excerpt" in prev
    assert "date" in prev
    assert "tags" in prev
    assert "content" not in prev
    assert "status" not in prev


async def test_nav_draft_excluded_from_neighbors(
    client: AsyncClient,
    insert: _Insert,
    make_post: _MakePost,
) -> None:
    await insert(
        make_post(id="old", date=dt.date(2026, 1, 1)),
        make_post(id="dft", date=dt.date(2026, 2, 1), status="draft"),
        make_post(id="new", date=dt.date(2026, 3, 1)),
    )
    r = await client.get("/v1/posts/new/nav")
    assert r.status_code == 200
    body = r.json()
    assert body["prev"]["id"] == "old"

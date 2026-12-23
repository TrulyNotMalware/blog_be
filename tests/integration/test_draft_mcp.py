import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

import app.server as server
from api.integrations.draft_mcp import DraftMcpGuard
from app.core.config.config import loader
from app.core.exception.error_base import CustomException
from app.core.exception.exception_handlers import custom_exception_handler
from app.draft.application.service import DraftService
from tests.integration.draft_app import (
    DRAFT_HEADERS,
    MCP_PATH,
    count_posts,
    enable_drafts,
    running_app,
)

_ACCEPT = {"Accept": "application/json, text/event-stream"}
_DRAFT = {"title": "From Claude", "content": "# Hi"}


@pytest.fixture(autouse=True)
def _enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    enable_drafts(monkeypatch)


def _rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


async def _post(
    client: AsyncClient,
    message: dict[str, Any],
    *,
    version: str = "2025-11-25",
    **headers: str,
) -> Response:
    return await client.post(
        MCP_PATH,
        json=message,
        headers=_ACCEPT | DRAFT_HEADERS | {"MCP-Protocol-Version": version} | headers,
    )


async def _create(client: AsyncClient, arguments: dict[str, Any]) -> dict[str, Any]:
    r = await _post(
        client, _rpc("tools/call", {"name": "create_draft", "arguments": arguments})
    )
    assert r.status_code == 200, r.text
    result: dict[str, Any] = r.json()["result"]
    return result


@pytest.mark.parametrize("version", ["2025-06-18", "2025-11-25"])
async def test_handshake_revision_lists_and_calls_the_only_tool(
    monkeypatch: pytest.MonkeyPatch, auth_headers: dict[str, str], version: str
) -> None:
    async with running_app(monkeypatch) as c:
        init = await _post(
            c,
            _rpc(
                "initialize",
                {
                    "protocolVersion": version,
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            ),
            version=version,
        )
        assert init.json()["result"]["protocolVersion"] == version
        assert set(init.json()["result"]["capabilities"]) == {"tools"}
        assert "mcp-session-id" not in init.headers

        listed = await _post(c, _rpc("tools/list", {}), version=version)
        (tool,) = listed.json()["result"]["tools"]
        assert tool["name"] == "create_draft"
        assert set(tool["inputSchema"]["properties"]) == {
            "title",
            "content",
            "excerpt",
            "tags",
            "kind",
        }
        assert tool["inputSchema"]["additionalProperties"] is False

        result = await _create(c, _DRAFT)
        assert not result.get("isError")
        receipt = json.loads(result["content"][0]["text"])
        assert set(receipt) == {"id", "status", "reviewPath"}

        assert (await c.get(f"/v1/posts/{receipt['id']}")).status_code == 404
        stored = await c.get(
            f"/v1/admin/posts/{receipt['id']}", headers=auth_headers
        )
        assert stored.json()["status"] == "draft"
        assert stored.json()["content"] == _DRAFT["content"]


async def test_stateless_revision_calls_the_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    version = "2026-07-28"
    params = {
        "name": "create_draft",
        "arguments": _DRAFT,
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        },
    }
    async with running_app(monkeypatch) as c:
        r = await _post(
            c,
            _rpc("tools/call", params),
            version=version,
            **{"Mcp-Method": "tools/call", "Mcp-Name": "create_draft"},
        )
    assert r.status_code == 200, r.text
    assert json.loads(r.json()["result"]["content"][0]["text"])["status"] == "draft"
    assert await count_posts() == 1


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        (_DRAFT | {"title": "x" * 201}, "title"),
        (_DRAFT | {"content": "x" * 200_001}, "content"),
        (_DRAFT | {"status": "published"}, "status"),
        (_DRAFT | {"tags": ["spam"]}, "Unknown tags: spam"),
        (_DRAFT | {"content": "a\0b"}, "NUL"),
        ({}, "title"),
    ],
    ids=["title", "content", "status", "tag", "nul", "empty"],
)
async def test_invalid_call_is_a_tool_error_and_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any], problem: str
) -> None:
    async with running_app(monkeypatch) as c:
        result = await _create(c, arguments)
    assert result["isError"] is True
    assert problem in result["content"][0]["text"]
    assert await count_posts() == 0


async def test_cap_is_a_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loader.config, "DRAFT_MAX_PENDING", 1)
    async with running_app(monkeypatch) as c:
        assert not (await _create(c, _DRAFT)).get("isError")
        result = await _create(c, _DRAFT)
    assert result["isError"] is True
    assert "DRAFT_LIMIT_REACHED" in result["content"][0]["text"]
    assert await count_posts() == 1


async def test_tool_does_not_need_the_request_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_session(app: ASGIApp) -> ASGIApp:
        return app

    monkeypatch.setattr(server, "SQLAlchemyMiddleware", _no_session)
    async with running_app(monkeypatch) as c:
        assert not (await _create(c, _DRAFT)).get("isError")
    assert await count_posts() == 1


async def test_unknown_tool_and_other_methods_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with running_app(monkeypatch) as c:
        for message in (
            _rpc("tools/call", {"name": "publish", "arguments": {}}),
            _rpc("resources/list", {}),
            _rpc("prompts/list", {}),
        ):
            assert "error" in (await _post(c, message)).json()


async def test_internal_error_detail_stays_on_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _boom(*_: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(DraftService, "submit", _boom)
    async with running_app(monkeypatch) as c:
        r = await _post(
            c, _rpc("tools/call", {"name": "create_draft", "arguments": _DRAFT})
        )
    assert "error" in r.json()
    assert "secret detail" not in r.text


@pytest.mark.parametrize(
    ("origin", "status"),
    [
        ("https://evil.example", 403),
        ("null", 403),
        ("https://claude.ai.evil.example", 403),
        ("https://claude.ai", 200),
        ("https://claude.com", 200),
    ],
)
async def test_origin_check(
    monkeypatch: pytest.MonkeyPatch, origin: str, status: int
) -> None:
    async with running_app(monkeypatch) as c:
        r = await _post(c, _rpc("tools/list", {}), Origin=origin)
    assert r.status_code == status
    if status == 403:
        assert r.json()["error"]["code"] == "FORBIDDEN"


async def _chunks(body: bytes) -> AsyncIterator[bytes]:
    for start in range(0, len(body), 100):
        yield body[start : start + 100]


@pytest.mark.parametrize("chunked", [False, True], ids=["content-length", "chunked"])
async def test_oversized_body_is_413(
    monkeypatch: pytest.MonkeyPatch, chunked: bool
) -> None:
    monkeypatch.setattr(loader.config, "MAX_REQUEST_BODY_BYTES", 500)
    body = json.dumps(
        _rpc("tools/call", {"name": "create_draft", "arguments": _DRAFT})
        | {"padding": "x" * 500}
    ).encode()
    async with running_app(monkeypatch) as c:
        r = await c.post(
            MCP_PATH,
            content=_chunks(body) if chunked else body,
            headers=_ACCEPT | DRAFT_HEADERS | {"Content-Type": "application/json"},
        )
    assert r.status_code == 413
    assert await count_posts() == 0


class _Recorder:
    def __init__(self) -> None:
        self.bodies: list[bytes] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.bodies.append(await Request(scope, receive).body())
        await PlainTextResponse("reached")(scope, receive, send)


async def test_guard_stops_requests_before_the_wrapped_app() -> None:
    inner = _Recorder()
    # No app-level body limit here: the guard's own limit has to hold.
    outer = Starlette(
        routes=[Route("/", endpoint=DraftMcpGuard(inner, max_body_size=10))],
        exception_handlers={CustomException: custom_exception_handler},
    )
    async with AsyncClient(
        transport=ASGITransport(app=outer), base_url="http://test"
    ) as c:
        evil = DRAFT_HEADERS | {"Origin": "https://evil.example"}
        assert (await c.post("/", content=b"not json")).status_code == 401
        assert (await c.post("/", content=b"x", headers=evil)).status_code == 403
        for content in (b"x" * 11, _chunks(b"x" * 101)):
            r = await c.post("/", content=content, headers=DRAFT_HEADERS)
            assert r.status_code == 413
        assert inner.bodies == []
        r = await c.post("/", content=b"x" * 10, headers=DRAFT_HEADERS)
        assert r.status_code == 200
    assert inner.bodies == [b"x" * 10]

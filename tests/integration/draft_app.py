from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

import app.server as server
from app.core.config.config import loader
from app.core.db.session import session
from app.core.db.standalone_session import standalone_session
from app.post.domain.entity import Post

DRAFT_TOKEN = "draft-token-for-tests"
DRAFT_HEADERS = {"X-Auth-Token": DRAFT_TOKEN}
DRAFTS_PATH = "/integrations/drafts"
MCP_PATH = "/integrations/mcp"


def enable_drafts(monkeypatch: pytest.MonkeyPatch) -> None:
    digest = sha256(DRAFT_TOKEN.encode()).hexdigest()
    monkeypatch.setattr(loader.config, "DRAFT_TOKEN_SHA256", digest)


@asynccontextmanager
async def running_app(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    """Not a fixture: the MCP session manager's task group has to be entered and left
    in the same task, and pytest-asyncio uses two for a fixture."""

    async def _keep_engine() -> None: ...

    # The engine belongs to the session-wide `_db_engine` fixture.
    monkeypatch.setattr(server, "init_engines", lambda **_: None)
    monkeypatch.setattr(server, "dispose_engines", _keep_engine)
    application = server.init_app()
    async with (
        application.router.lifespan_context(application),
        AsyncClient(
            transport=ASGITransport(app=application, raise_app_exceptions=False),
            base_url="http://test",
        ) as client,
    ):
        yield client


@standalone_session
async def count_posts() -> int:
    return int(await session.scalar(select(func.count()).select_from(Post)) or 0)

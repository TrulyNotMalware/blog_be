from typing import Any

from mcp.server import Server, ServerRequestContext
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INVALID_PARAMS,
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)
from pydantic import ValidationError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.requests import ClientDisconnect, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config.config import loader
from app.core.db.standalone_session import standalone_session
from app.core.exception.error_base import CustomException, Forbidden
from app.core.fastapi.nul_characters import reject_nul
from app.core.security.draft_token import verify_draft_token
from app.draft.application.schemas import DraftCreate, DraftReceipt
from app.draft.application.service import get_draft_service

DRAFT_MCP_PATH = "/integrations/mcp"

_CREATE_DRAFT = Tool(
    name="create_draft",
    title="Create blog draft",
    description=(
        "Submit a blog post draft (Markdown) for the blog owner to review. The draft "
        "stays private until the owner publishes it. Returns the draft id; drafts "
        "cannot be read, changed or published with this tool."
    ),
    input_schema=DraftCreate.model_json_schema(),
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    ),
)


class DraftMcpGuard:
    def __init__(self, app: ASGIApp, *, max_body_size: int) -> None:
        self._app = app
        self._limited = RequestBodyLimitMiddleware(
            self._forward, max_body_size=max_body_size
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        verify_draft_token(headers)
        allowed_origins = loader.config.draft_mcp_allowed_origins_list
        if any(o not in allowed_origins for o in headers.getlist("Origin")):
            raise Forbidden("Origin not allowed")
        await self._limited(scope, receive, send)

    async def _forward(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Read the body here: the SDK's app is a Starlette app of its own and turns
        # the 413 that receive() raises for a chunked body into a 500.
        try:
            body = await Request(scope, receive).body()
        except ClientDisconnect as exc:
            raise HTTPException(status_code=400) from exc
        unread: list[Message] = [{"type": "http.request", "body": body}]

        async def replay() -> Message:
            return unread.pop() if unread else await receive()

        await self._app(scope, replay, send)


# The SDK may run a handler outside the request's task, so the session that
# SQLAlchemyMiddleware binds to the request cannot be relied on here.
@standalone_session
async def _submit(payload: DraftCreate) -> DraftReceipt:
    service = await get_draft_service()
    return await service.submit(payload)


def _text_result(text: str, *, is_error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(text=text)], is_error=is_error)


async def _list_tools(
    _ctx: ServerRequestContext[Any], _params: PaginatedRequestParams | None
) -> ListToolsResult:
    return ListToolsResult(tools=[_CREATE_DRAFT])


async def _call_tool(
    _ctx: ServerRequestContext[Any], params: CallToolRequestParams
) -> CallToolResult:
    if params.name != _CREATE_DRAFT.name:
        raise MCPError(INVALID_PARAMS, f"Unknown tool: {params.name}")
    try:
        reject_nul(params.arguments)
        receipt = await _submit(DraftCreate.model_validate(params.arguments or {}))
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_url=False, include_input=False)
        ]
        return _text_result("; ".join(problems), is_error=True)
    except CustomException as exc:
        return _text_result(f"{exc.code.value}: {exc.message}", is_error=True)
    return _text_result(receipt.model_dump_json(by_alias=True))


def create_draft_mcp() -> tuple[Server[Any], ASGIApp]:
    server: Server[Any] = Server(
        "blog-drafts", on_list_tools=_list_tools, on_call_tool=_call_tool
    )
    max_body_size = loader.config.MAX_REQUEST_BODY_BYTES
    app = server.streamable_http_app(
        streamable_http_path=DRAFT_MCP_PATH,
        stateless_http=True,
        json_response=True,
        max_request_body_size=max_body_size,
        # Behind the gateway the Host header is the in-cluster service name;
        # DraftMcpGuard checks Origin.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    return server, DraftMcpGuard(app, max_body_size=max_body_size)

import hmac
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, nullcontext

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp

from api.integrations.draft_mcp import DRAFT_MCP_PATH, create_draft_mcp
from api.integrations.drafts import router as drafts_router
from api.root_router import root_router
from app.core.config.config import loader
from app.core.db.schema import init_schema
from app.core.db.session import dispose_engines, init_engines
from app.core.exception.error_base import CustomException
from app.core.exception.exception_handlers import (
    custom_exception_handler,
    validation_exception_handler,
)
from app.core.fastapi.middlewares.sqlalchemy import SQLAlchemyMiddleware
from app.core.fastapi.nul_characters import reject_nul_in_request


class LoginRateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app: ASGIApp,
        *,
        max_attempts: int = 5,
        window_seconds: int = 60,
    ) -> None:
        super().__init__(app)
        self._max = max_attempts
        self._window = window_seconds
        self._attempts: dict[str, list[float]] = {}

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if request.scope["path"].endswith("/auth/login") and request.method == "POST":
            # uvicorn already resolves X-Forwarded-For from trusted proxies. Reading the
            # header here would let a caller pick a fresh bucket for every attempt.
            ip = (request.client.host if request.client else None) or "unknown"
            now = time.monotonic()
            window = [t for t in self._attempts.get(ip, []) if now - t < self._window]
            if len(window) >= self._max:
                return JSONResponse(
                    {"error": {"code": "TOO_MANY_REQUESTS", "message": "Too many login attempts"}},  # noqa: E501
                    status_code=429,
                )
            window.append(now)
            self._attempts[ip] = window
        return await call_next(request)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        return response


class GatewaySharedSecretMiddleware(BaseHTTPMiddleware):
    # Neither caller sends the hop header: k8s probes, and the gateway's own JWKS fetch,
    # which does not go through its filter chain.
    PROBE_PATHS = ("/healthz", "/.well-known/jwks.json")
    HEADER = "X-Gateway-Auth"

    def __init__(self, app: ASGIApp, *, expected_secret: str) -> None:
        super().__init__(app)
        self._expected = expected_secret

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if not self._expected:
            return await call_next(request)
        # Not request.url.path: on Starlette < 1.0.1 a forged Host header could make it
        # read "/healthz" for any route (CVE-2026-48710).
        if request.scope["path"] in self.PROBE_PATHS:
            return await call_next(request)
        supplied = request.headers.get(self.HEADER, "")
        if not _constant_time_equal(supplied, self._expected):
            return JSONResponse(
                {"error": {"code": "GATEWAY_HOP_MISSING",
                           "message": "Request must traverse the gateway."}},
                status_code=401,
            )
        return await call_next(request)


def _constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncGenerator[None]:
    init_engines(database_url=loader.config.DATABASE_URL, echo=loader.config.DEBUG)
    await init_schema()
    try:
        async with application.state.run_draft_mcp():
            yield
    finally:
        await dispose_engines()


def init_middleware() -> list[Middleware]:
    """Outermost first. In prod the gateway does CORS, security headers, rate limit."""
    cfg = loader.config
    middleware: list[Middleware] = []

    if cfg.is_prod:
        middleware.append(
            Middleware(
                GatewaySharedSecretMiddleware,
                expected_secret=cfg.GATEWAY_SHARED_SECRET,
            ),
        )
    else:
        middleware.extend(
            [
                Middleware(
                    CORSMiddleware,
                    allow_origins=cfg.cors_origins_list,
                    allow_credentials=True,
                    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                    allow_headers=["Authorization", "Content-Type"],
                ),
                Middleware(SecurityHeadersMiddleware),
                Middleware(LoginRateLimitMiddleware),
            ]
        )
    middleware.append(Middleware(SQLAlchemyMiddleware))
    return middleware


def init_app() -> FastAPI:
    is_prod = loader.config.is_prod
    application = FastAPI(
        lifespan=lifespan,
        title="blog_be",
        description="Backend for blog_ui (Next.js)",
        version="0.1.0",
        docs_url=None if is_prod else "/swagger_ui",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
        # A slash redirect is built from the Host header; behind the gateway that is
        # the in-cluster service name, which the 307 would hand to the client.
        redirect_slashes=False,
        max_body_size=loader.config.MAX_REQUEST_BODY_BYTES,
        middleware=init_middleware(),
        dependencies=[Depends(reject_nul_in_request)],
    )
    application.include_router(root_router)
    application.state.run_draft_mcp = nullcontext
    if loader.config.DRAFT_TOKEN_SHA256:
        application.include_router(drafts_router)
        mcp_server, mcp_app = create_draft_mcp()
        application.router.routes.append(Route(DRAFT_MCP_PATH, endpoint=mcp_app))
        application.state.run_draft_mcp = mcp_server.session_manager.run
    application.add_exception_handler(CustomException, custom_exception_handler)
    application.add_exception_handler(
        RequestValidationError,
        validation_exception_handler,
    )
    return application


app = init_app()

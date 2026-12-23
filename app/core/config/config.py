from __future__ import annotations

import os
import re
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROD_ENV_NAMES = frozenset({"prod", "production"})

# Not a setting: the gateway pins RS256 too, and a mismatch fails silently.
JWT_ALGORITHM = "RS256"
_MIN_GATEWAY_SHARED_SECRET_LEN = 32
_PLACEHOLDER_MARKER = "REPLACE_ME"


class Config(BaseSettings):
    ENV: str = "local"
    DEBUG: bool = False
    APP_HOST: str = "0.0.0.0"  # noqa: S104
    APP_PORT: int = 8080
    WORKERS: int = 1

    DATABASE_URL: str = "postgresql+asyncpg://blog:blog@localhost:5432/blog"
    # Connections per worker process. (DB_POOL_SIZE + DB_MAX_OVERFLOW) x WORKERS x
    # pods must stay under Postgres max_connections; see k8s/configmap.yaml.
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 1
    # Without these a query stuck on a lock holds the request and shutdown open:
    # pool_timeout only bounds the wait for a pooled connection.
    DB_STATEMENT_TIMEOUT_MS: int = 15_000
    DB_LOCK_TIMEOUT_MS: int = 5_000
    DB_IDLE_IN_TRANSACTION_TIMEOUT_MS: int = 30_000
    # Keep it above the statement timeout and below terminationGracePeriodSeconds, so
    # the lifespan shutdown still runs before Kubernetes sends SIGKILL.
    GRACEFUL_SHUTDOWN_SECONDS: int = 20

    CORS_ORIGINS: str = "http://localhost:3000"

    # Same value as the gateway's RequestSize filter, which only sees Content-Length.
    MAX_REQUEST_BODY_BYTES: int = 5_000_000

    JWT_PRIVATE_KEY_PEM: str = ""
    JWT_KID: str = "v1"
    JWT_ACCESS_EXPIRE_MINUTES: int = 15
    JWT_REFRESH_EXPIRE_MINUTES: int = 60 * 24 * 7
    JWT_ISSUER: str = "blog-be"
    # Service-specific, so a leaked token cannot be replayed against another backend
    # that trusts this signing key.
    JWT_AUDIENCE: str = "blog-be"

    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD_HASH: str = ""

    # Empty = the X-Gateway-Auth check is disabled (rejected in prod).
    GATEWAY_SHARED_SECRET: str = ""

    # Empty = the /integrations paths do not exist.
    DRAFT_TOKEN_SHA256: str = ""
    # Requests without an Origin header (servers, scripts) are not affected.
    DRAFT_MCP_ALLOWED_ORIGINS: str = "https://claude.ai,https://claude.com"
    # Submissions stop while this many posts have status "draft".
    DRAFT_MAX_PENDING: int = 50

    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        extra="ignore",
        # Validation errors end up in the crash log, and the likeliest mistake is
        # to configure a secret where its hash belongs.
        hide_input_in_errors=True,
    )

    @field_validator("DRAFT_TOKEN_SHA256")
    @classmethod
    def _check_draft_token_hash(cls, v: str) -> str:
        if v and not re.fullmatch(r"[0-9a-fA-F]{64}", v):
            msg = "DRAFT_TOKEN_SHA256 must be exactly 64 hex characters"
            raise ValueError(msg)
        return v.lower()

    @model_validator(mode="after")
    def _prod_checks(self) -> Config:
        if self.is_prod:
            self._check_prod_jwt_private_key()
            # The gateway's KidPresenceValidator rejects tokens with a blank kid.
            if not self.JWT_KID.strip():
                msg = "JWT_KID must be a non-blank string in prod"
                raise ValueError(msg)
            self._check_prod_gateway_secret()
            if self.DEBUG:
                object.__setattr__(self, "DEBUG", False)
        return self

    def _check_prod_jwt_private_key(self) -> None:
        pem = self.JWT_PRIVATE_KEY_PEM.strip()
        if not pem:
            msg = "JWT_PRIVATE_KEY_PEM must be configured in prod"
            raise ValueError(msg)
        try:
            key = serialization.load_pem_private_key(
                pem.encode("utf-8"), password=None
            )
        except Exception as e:
            msg = "JWT_PRIVATE_KEY_PEM is not a valid PEM-encoded private key"
            raise ValueError(msg) from e
        if not isinstance(key, RSAPrivateKey):
            msg = "JWT_PRIVATE_KEY_PEM must be an RSA key (RS256 is pinned)"
            raise TypeError(msg)

    def _check_prod_gateway_secret(self) -> None:
        secret = self.GATEWAY_SHARED_SECRET.strip()
        if not secret:
            msg = (
                "GATEWAY_SHARED_SECRET must be set in prod — "
                "blank lets any in-cluster caller skip the gateway"
            )
            raise ValueError(msg)
        if _PLACEHOLDER_MARKER in secret:
            # The public placeholder in k8s/secret.example.yaml passes the length check.
            msg = "GATEWAY_SHARED_SECRET is still the placeholder from the template"
            raise ValueError(msg)
        if len(secret) < _MIN_GATEWAY_SHARED_SECRET_LEN:
            msg = (
                "GATEWAY_SHARED_SECRET must be at least "
                f"{_MIN_GATEWAY_SHARED_SECRET_LEN} chars in prod "
                f"(got {len(secret)})"
            )
            raise ValueError(msg)

    @property
    def is_prod(self) -> bool:
        """Use this, not `ENV == "prod"`, which misses the `production` spelling."""
        return self.ENV.lower() in PROD_ENV_NAMES

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def draft_mcp_allowed_origins_list(self) -> list[str]:
        origins = self.DRAFT_MCP_ALLOWED_ORIGINS.split(",")
        return [o.strip() for o in origins if o.strip()]


def _resolve_env_files() -> tuple[Path, ...]:
    """Later files override earlier ones."""
    env = os.environ.get("ENV", "local").lower()
    candidates = [
        Path(".env"),
        Path(f".env.{env}"),
        Path(".env.local"),
        Path(f".env.{env}.local"),
    ]
    if env in PROD_ENV_NAMES:
        for alias in PROD_ENV_NAMES - {env}:
            candidates.extend(
                [
                    Path(f".env.{alias}"),
                    Path(f".env.{alias}.local"),
                ],
            )
    return tuple(p for p in candidates if p.is_file())


class ConfigLoader:
    def __init__(self) -> None:
        self._config: Config | None = None

    @property
    def config(self) -> Config:
        if self._config is None:
            files = _resolve_env_files()
            self._config = Config(_env_file=files or None)  # type: ignore[call-arg]
        return self._config


loader = ConfigLoader()

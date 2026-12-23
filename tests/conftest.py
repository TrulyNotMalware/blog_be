"""Integration tests TRUNCATE every table: never point TEST_DATABASE_URL at the
database the app uses."""

import os
from collections.abc import AsyncIterator

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from api.root_router import root_router
from app.core.config.config import loader
from app.core.exception.error_base import CustomException
from app.core.exception.exception_handlers import custom_exception_handler

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

TEST_RSA_KID = "test-kid"


def _generate_test_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


TEST_RSA_PRIVATE_PEM = _generate_test_pem()


@pytest.fixture(autouse=True)
def _patch_test_rsa_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests that replace `loader._config` must supply the key and kid themselves."""
    cfg = loader.config
    monkeypatch.setattr(cfg, "JWT_PRIVATE_KEY_PEM", TEST_RSA_PRIVATE_PEM)
    monkeypatch.setattr(cfg, "JWT_KID", TEST_RSA_KID)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # `pytestmark` in a conftest.py does not mark tests.
    integration_dir = "tests/integration/"
    for item in items:
        if integration_dir in str(item.path):
            item.add_marker(pytest.mark.integration)
    if TEST_DATABASE_URL:
        return
    skip = pytest.mark.skip(reason="TEST_DATABASE_URL not set")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def app() -> FastAPI:
    application = FastAPI()
    application.include_router(root_router)
    application.add_exception_handler(CustomException, custom_exception_handler)
    return application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

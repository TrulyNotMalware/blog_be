import pytest
from pydantic import ValidationError

from app.core.config.config import Config

_HASH = "0123456789abcdef" * 4


@pytest.mark.parametrize("env", ["local", "prod"])
@pytest.mark.parametrize(
    "value", [_HASH[:-1], _HASH + "0", "g" * 64, _HASH + "\n", "raw-token", " "]
)
def test_malformed_draft_token_hash_fails_at_startup(env: str, value: str) -> None:
    with pytest.raises(ValidationError, match="DRAFT_TOKEN_SHA256 must be") as exc:
        Config(ENV=env, DRAFT_TOKEN_SHA256=value)
    assert value.strip() == "" or value.strip() not in str(exc.value)


@pytest.mark.parametrize("value", ["", _HASH, _HASH.upper()])
def test_draft_token_hash_is_normalized(value: str) -> None:
    assert value.lower() == Config(DRAFT_TOKEN_SHA256=value).DRAFT_TOKEN_SHA256


def test_draft_origins_default_to_claude() -> None:
    assert Config().draft_mcp_allowed_origins_list == [
        "https://claude.ai",
        "https://claude.com",
    ]

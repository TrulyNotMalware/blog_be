import json

from fastapi import Request

from app.core.exception.codes import ErrorCode
from app.core.exception.error_base import CustomException


def _nul_error() -> CustomException:
    return CustomException(
        ErrorCode.VALIDATION_ERROR, "NUL characters are not allowed", 422
    )


def reject_nul(value: object) -> None:
    """PostgreSQL text and jsonb cannot hold U+0000; storing or querying it is a 500."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if "\0" in item:
                raise _nul_error()
        elif isinstance(item, dict):
            pending.extend(item.items())
        elif isinstance(item, list | tuple):
            pending.extend(item)


def _has_nul_escape(body: bytes) -> bool:
    """Runs before authentication on up to MAX_REQUEST_BODY_BYTES, so it must not parse.
    A raw NUL is invalid JSON; only the escape can produce one."""
    try:
        # json.loads also accepts UTF-16 and UTF-32, where the escape has other bytes.
        text = body.decode(json.detect_encoding(body), "surrogatepass")
    except UnicodeDecodeError:
        return False
    # Dropping escaped backslashes tells the escape from the text `\\u0000`.
    return r"\u0000" in text and r"\u0000" in text.replace(r"\\", "")


async def reject_nul_in_request(request: Request) -> None:
    reject_nul([*request.path_params.values(), *request.query_params.multi_items()])
    if request.method in {"POST", "PUT", "PATCH"} and _has_nul_escape(
        await request.body()
    ):
        raise _nul_error()

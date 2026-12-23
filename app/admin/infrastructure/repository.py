import datetime as dt

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.admin.domain.entity import Admin
from app.admin.domain.refresh_token import RefreshToken
from app.core.db.session import session


async def get_admin(username: str) -> Admin | None:
    result = await session.execute(select(Admin).where(Admin.username == username))
    return result.scalar_one_or_none()


async def upsert_admin(username: str, password_hash: str) -> Admin:
    """ON CONFLICT keeps concurrent first logins from racing into a PK conflict."""
    stmt = (
        pg_insert(Admin)
        .values(username=username, password_hash=password_hash)
        .on_conflict_do_nothing(index_elements=["username"])
    )
    await session.execute(stmt)
    await session.flush()
    admin = await get_admin(username)
    assert admin is not None
    return admin


async def increment_token_version(username: str) -> int:
    await session.execute(
        update(Admin)
        .where(Admin.username == username)
        .values(token_version=Admin.token_version + 1)
    )
    await session.flush()
    admin = await get_admin(username)
    assert admin is not None
    return admin.token_version


async def record_refresh_token(
    jti: str, subject: str, expires_at: dt.datetime
) -> None:
    await session.execute(
        pg_insert(RefreshToken).values(
            jti=jti, subject=subject, status="active", expires_at=expires_at
        )
    )
    await session.flush()


async def get_refresh_token(jti: str) -> RefreshToken | None:
    result = await session.execute(
        select(RefreshToken).where(RefreshToken.jti == jti)
    )
    return result.scalar_one_or_none()


async def claim_refresh_token_rotation(jti: str) -> bool:
    """A single UPDATE, so two concurrent refreshes of one token cannot both succeed.
    The expiry check uses the database clock to avoid app/DB clock skew."""
    result = await session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.jti == jti,
            RefreshToken.status == "active",
            RefreshToken.expires_at > func.now(),
        )
        .values(status="rotated")
        .returning(RefreshToken.jti)
    )
    return result.scalar_one_or_none() is not None


async def revoke_refresh_tokens(subject: str) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.subject == subject)
        .values(status="revoked")
    )
    await session.flush()

from sqlalchemy import func, select

from app.core.db.session import session
from app.post.domain.entity import Post

_INBOX_LOCK_KEY = 7_236_481_905


class DraftRepository:
    async def lock_inbox(self) -> None:
        await session.execute(select(func.pg_advisory_xact_lock(_INBOX_LOCK_KEY)))

    async def count_pending(self) -> int:
        stmt = select(func.count()).select_from(Post).where(Post.status == "draft")
        return int((await session.execute(stmt)).scalar_one())

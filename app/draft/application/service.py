import secrets
from datetime import UTC, datetime
from functools import lru_cache

from app.core.config.config import loader
from app.core.db.transactional import Transactional
from app.core.exception.error_base import DraftLimitReached, UnknownTags
from app.core.utils.slug import normalize_tag, slugify
from app.draft.application.schemas import DraftCreate, DraftReceipt
from app.draft.infrastructure.repository import DraftRepository
from app.post.application.schemas import PostCreate
from app.post.application.service import PostService
from app.tag.infrastructure.repository import TagRepository

_MAX_SLUG_LENGTH = 60


def _new_post_id(title: str) -> str:
    slug = slugify(title)[:_MAX_SLUG_LENGTH].rstrip("-") or "draft"
    return f"{slug}-{secrets.token_hex(4)}"


def _read_time(content: str) -> str:
    # Must match the admin editor in blog_ui, which recomputes it only on edit.
    return f"{max(1, round(len(content) / 250))}분"


class DraftService:
    def __init__(self) -> None:
        self.draft_repo = DraftRepository()
        self.tag_repo = TagRepository()
        self.post_service = PostService()

    @Transactional()
    async def submit(self, payload: DraftCreate) -> DraftReceipt:
        await self.draft_repo.lock_inbox()
        limit = loader.config.DRAFT_MAX_PENDING
        if await self.draft_repo.count_pending() >= limit:
            raise DraftLimitReached(limit)
        await self._require_existing_tags(payload.tags)

        post = await self.post_service.create(
            PostCreate(
                id=_new_post_id(payload.title),
                title=payload.title,
                excerpt=payload.excerpt,
                content=payload.content,
                tags=payload.tags,
                date=datetime.now(tz=UTC).date(),
                read_time=_read_time(payload.content),
                kind=payload.kind,
                status="draft",
            )
        )
        return DraftReceipt(id=post.id)

    async def _require_existing_tags(self, tags: list[str]) -> None:
        # GET /v1/tags lists every tag row, used or not: creating one here would
        # publish the caller's text before the owner has reviewed anything.
        names = {normalize_tag(t) for t in tags}
        existing = {t.name for t in await self.tag_repo.get_many(sorted(names))}
        if unknown := sorted(names - existing):
            raise UnknownTags(unknown)


@lru_cache
def _draft_service() -> DraftService:
    return DraftService()


async def get_draft_service() -> DraftService:
    return _draft_service()

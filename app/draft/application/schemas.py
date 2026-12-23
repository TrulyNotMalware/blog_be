from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.post.application.schemas import PostKind


class DraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=200_000, description="Markdown body")
    excerpt: str = Field(
        default="", max_length=500, description="One or two sentence summary"
    )
    tags: list[Annotated[str, Field(min_length=1, max_length=50)]] = Field(
        default_factory=list,
        max_length=10,
        description="Tags that already exist on the blog",
    )
    kind: PostKind = "essay"


class DraftReceipt(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    id: str
    status: Literal["draft"] = "draft"
    review_path: Literal["/admin/drafts"] = "/admin/drafts"

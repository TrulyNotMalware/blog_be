from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.core.security.draft_token import require_draft_token
from app.draft.application.schemas import DraftCreate, DraftReceipt
from app.draft.application.service import DraftService, get_draft_service

router = APIRouter(prefix="/integrations", tags=["integrations"])

ServiceDep = Annotated[DraftService, Depends(get_draft_service)]


@router.post(
    "/drafts",
    response_model=DraftReceipt,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_draft_token)],
)
async def submit_draft(payload: DraftCreate, service: ServiceDep) -> DraftReceipt:
    return await service.submit(payload)

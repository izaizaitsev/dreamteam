"""Draft review HTTP endpoints."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from .dependencies import ai_failure, appeal_editor, auth, lawyer
from .draft_progress import draft_response
from ..services import draft_chat, review
from ..services.draft_storage import ReviewError, check_base, pending_draft

router = APIRouter()


class DraftVersionInput(BaseModel):
    base_review_run_id: str | None = Field(default=None, max_length=64)


class DraftEdit(DraftVersionInput):
    text: str = Field(min_length=1, max_length=100000)
    actor: str = Field(min_length=1)
    base_text: str | None = Field(default=None, max_length=100000)


class Review(DraftVersionInput):
    actor: str = Field(min_length=1)
    text: str | None = Field(default=None, min_length=1, max_length=100000)
    base_text: str | None = Field(default=None, max_length=100000)


class ChatInput(DraftVersionInput):
    instruction: str = Field(min_length=1, max_length=8000)
    text: str = Field(min_length=1, max_length=100000)
    base_text: str = Field(max_length=100000)


@router.post("/api/drafts/{draft_id}/chat", dependencies=[Depends(appeal_editor)])
async def chat(draft_id: str, body: ChatInput, request: Request, role: str = Depends(auth)):
    async def work(progress):
        try:
            return await draft_chat.refine(draft_id, body.instruction, body.text, body.base_text, role,
                                           body.base_review_run_id, progress=progress)
        except ReviewError as exc:
            translate(exc)
        except Exception as exc:
            ai_failure(exc)
    return await draft_response(request, work)


def translate(exc: ReviewError):
    raise HTTPException(exc.status_code, str(exc)) from exc


@router.put("/api/drafts/{draft_id}", dependencies=[Depends(appeal_editor)])
async def edit_draft(draft_id: str, body: DraftEdit, request: Request):
    async def work(progress):
        try:
            return await draft_chat.update_draft(pending_draft(draft_id), body.text, body.actor,
                                                 base_text=body.base_text, base_review_run_id=body.base_review_run_id,
                                                 progress=progress)
        except ReviewError as exc:
            translate(exc)
    return await draft_response(request, work)


async def finalize(draft_id: str, body: Review, state: str):
    try:
        draft = pending_draft(draft_id)
        check_base(draft, body.base_text, body.base_review_run_id)
        if body.text is not None and body.text != draft["edited_text"]:
            result = await draft_chat.update_draft(draft, body.text, body.actor)
            return {**result, "draft_id": draft_id, "status": "PENDING", "confirmation_required": True}
        return review.review_draft(draft, body.actor, state)
    except ReviewError as exc:
        translate(exc)


@router.post("/api/drafts/{draft_id}/approve", dependencies=[Depends(lawyer)])
async def approve(draft_id: str, body: Review):
    return await finalize(draft_id, body, "APPROVED")


@router.post("/api/drafts/{draft_id}/reject", dependencies=[Depends(lawyer)])
async def reject(draft_id: str, body: Review):
    return await finalize(draft_id, body, "REJECTED")


@router.get("/api/drafts/{draft_id}/export-docx", dependencies=[Depends(appeal_editor)])
def export_docx(draft_id: str):
    try:
        path = review.export_docx(draft_id)
    except ReviewError as exc:
        translate(exc)
    return FileResponse(path, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        filename=f"response-{draft_id}.docx")

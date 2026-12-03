"""Human review and approved document lifecycle."""
import json
from pathlib import Path
from docx import Document
from ..repositories import database as repository
from ..core.settings import settings
from .draft_storage import ReviewError, guard_draft, set_appeal_status


def review_draft(draft: dict, actor: str, state: str) -> dict:
    draft_id = draft["id"]
    appeal_id = draft["appeal_id"]
    payload = json.loads(draft["ai_payload"])
    details = {"draft_id": draft_id, "quality_status": (payload.get("quality_review") or {}).get("status")}
    with repository.db() as conn:
        guard_draft(conn, appeal_id, draft)
        original = conn.execute("""SELECT answer FROM draft_versions WHERE draft_id=?
                                   ORDER BY created_at,iteration LIMIT 1""", (draft_id,)).fetchone()
        original_text = original["answer"] if original else payload.get("full_text")
        details["changed"] = draft["edited_text"] != payload.get("original_full_text", original_text)
        conn.execute("UPDATE drafts SET status=?,reviewer=?,reviewed_at=? WHERE id=?",
                     (state, actor, repository.now(), draft_id))
        set_appeal_status(conn, appeal_id, state)
        conn.execute("INSERT INTO audit VALUES (?,?,?,?,?,?)",
                     (repository.uid(), appeal_id, "draft_" + state.lower(), actor,
                      json.dumps(details), repository.now()))
    return {"status": state, "draft_id": draft_id}


def export_docx(draft_id: str) -> Path:
    draft = repository.one("SELECT * FROM drafts WHERE id=?", (draft_id,))
    if not draft:
        raise ReviewError(404, "Черновик не найден")
    if draft["status"] != "APPROVED":
        raise ReviewError(409, "Экспорт итогового ответа возможен после одобрения")
    path = Path(settings.storage_base_path) / f"{draft_id}.docx"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = Document()
    document.add_heading("Ответ на обращение", level=1)
    for paragraph in draft["edited_text"].split("\n"):
        document.add_paragraph(paragraph)
    document.save(path)
    repository.execute("UPDATE drafts SET document_uri=? WHERE id=?", (str(path), draft_id))
    repository.audit(draft["appeal_id"], "docx_exported", draft["reviewer"], {"draft_id": draft_id})
    return path

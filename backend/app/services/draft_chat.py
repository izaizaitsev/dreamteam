"""Start a fresh generation and review cycle after employee input."""
import json

from ..repositories import database as s
from .draft_agents import Progress, ignore_progress, revise, run_cycle
from .draft_storage import ReviewError, check_base, guard_draft, pending_draft, record_versions, set_appeal_status
from .processing import draft_evidence


def history(draft_id: str) -> list[dict]:
    return s.all_rows("""SELECT id,role,content,snapshot_text,created_at FROM draft_chat
                         WHERE draft_id=? ORDER BY rowid""", (draft_id,))


async def update_draft(draft: dict, current_text: str, actor: str, *,
                       instruction: str | None = None, base_text: str | None = None,
                       base_review_run_id: str | None = None, progress: Progress = ignore_progress) -> dict:
    if not current_text.strip():
        raise ReviewError(400, "Введите непустой текст черновика")
    check_base(draft, base_text, base_review_run_id)
    draft_id = draft["id"]
    appeal_id = draft["appeal_id"]
    appeal = s.one("SELECT * FROM appeals WHERE id=?", (appeal_id,))
    if not appeal or appeal["status"] == "RESOLVED":
        raise ReviewError(409, "Обращение уже закрыто")
    payload = json.loads(draft["ai_payload"])
    if instruction is None and draft["edited_text"] == current_text:
        return {"status": "saved", "edited_text": current_text, "quality_review": payload.get("quality_review")}

    progress("context", None)
    evidence = draft_evidence(
        appeal, json.loads(appeal["raw_payload"]), s.latest(appeal_id, "context") or [],
        payload.get("templates", []), s.latest(appeal_id, "similar_cases") or [],
        payload.get("generation_instruction") or "",
    )
    if instruction is not None:
        evidence["history"].append({"role": "user", "content": instruction})

    async def first():
        return await revise(evidence, current_text, instruction or "",
                            preserve_text=instruction is None)

    versions = await run_cycle(first, evidence, fallback_text=current_text, progress=progress)
    final = versions[-1]
    review = final["quality_review"]
    if "quality_review" not in payload:
        payload["original_full_text"] = payload.get("full_text")
    payload.update(final)
    run_id = s.uid()
    payload["review_run_id"] = run_id
    payload.pop("variants", None)
    payload["legal_sources"] = [
        *evidence["legal_sources"],
        *(source for source in (final["garant_report"] or {}).get("sources", []) if source["text"]),
    ]
    progress("saving", len(versions))
    with s.db() as conn:
        guard_draft(conn, appeal_id, draft)
        conn.execute("UPDATE drafts SET edited_text=?,ai_payload=? WHERE id=?",
                     (final["full_text"], json.dumps(payload, ensure_ascii=False), draft_id))
        record_versions(conn, draft_id, run_id, versions, input_text=current_text, instruction=instruction)
        if instruction is not None:
            message = final.get("message") or "Сохранён текст сотрудника. Требуется ручная доработка."
            for role, content, snapshot in (("user", instruction, current_text),
                                            ("assistant", message, final["full_text"])):
                conn.execute("INSERT INTO draft_chat (id,draft_id,role,content,snapshot_text,created_at) VALUES (?,?,?,?,?,?)",
                             (s.uid(), draft_id, role, content, snapshot, s.now()))
        details = {"draft_id": draft_id, "model": review.get("model"), "iterations": len(versions),
                   "quality_status": review["status"]}
        conn.execute("INSERT INTO audit VALUES (?,?,?,?,?,?)",
                     (s.uid(), appeal_id, "draft_refined" if instruction is not None else "draft_edited",
                      actor, json.dumps(details), s.now()))
        set_appeal_status(conn, appeal_id, "READY_FOR_REVIEW")
    return {"status": "saved", "edited_text": final["full_text"], "quality_review": review,
            "ai_payload": payload, "chat": history(draft_id)}


async def refine(draft_id: str, instruction: str, current_text: str, base_text: str, actor: str,
                 base_review_run_id: str | None = None, *, progress: Progress = ignore_progress) -> dict:
    if not instruction.strip():
        raise ReviewError(400, "Введите исправление")
    return await update_draft(pending_draft(draft_id), current_text, actor,
                              instruction=instruction.strip(), base_text=base_text,
                              base_review_run_id=base_review_run_id, progress=progress)

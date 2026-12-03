"""Concurrency checks and immutable snapshots shared by draft entry points."""
import json
from ..repositories import database as s


class ReviewError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


LATEST_DRAFT = "SELECT * FROM drafts WHERE appeal_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1"


def pending_draft(draft_id: str) -> dict:
    draft = s.one("SELECT * FROM drafts WHERE id=?", (draft_id,))
    if not draft:
        raise ReviewError(404, "Черновик не найден")
    if draft["status"] != "PENDING":
        raise ReviewError(409, "Черновик уже рассмотрен")
    return draft


def check_base(draft: dict, text: str | None, review_run_id: str | None):
    if ((text is not None and draft["edited_text"] != text) or
            (review_run_id is not None and json.loads(draft["ai_payload"]).get("review_run_id") != review_run_id)):
        raise ReviewError(409, "Черновик изменился. Обновите карточку обращения")


def lock_appeal(conn, appeal_id: str):
    row = conn.execute("UPDATE appeals SET updated_at=updated_at WHERE id=? RETURNING status",
                       (appeal_id,)).fetchone()
    if row is None:
        raise ReviewError(404, "Обращение не найдено")
    return row["status"]


def guard_draft(conn, appeal_id: str, expected: dict | None):
    if lock_appeal(conn, appeal_id) == "RESOLVED":
        raise ReviewError(409, "Обращение уже закрыто")
    latest = conn.execute(LATEST_DRAFT, (appeal_id,)).fetchone()
    if ((latest is None) != (expected is None) or
            expected is not None and any(latest[key] != expected[key]
                                         for key in ("id", "status", "edited_text", "ai_payload"))):
        raise ReviewError(409, "Черновик изменился. Обновите карточку обращения")


def clarification_history(appeal_id: str) -> list[dict]:
    return s.all_rows("""SELECT c.role,c.content FROM draft_chat c JOIN drafts d ON d.id=c.draft_id
                         WHERE d.appeal_id=? ORDER BY c.rowid""", (appeal_id,))


def set_appeal_status(conn, appeal_id: str, status: str, error: str | None = None):
    conn.execute("UPDATE appeals SET status=?,error=?,updated_at=? WHERE id=?",
                 (status, error, s.now(), appeal_id))
    conn.execute("INSERT INTO audit VALUES (?,?,?,?,?,?)",
                 (s.uid(), appeal_id, "stage", None,
                  json.dumps({"stage": status, "error": error}, ensure_ascii=False), s.now()))


def record_versions(conn, draft_id: str, run_id: str, versions: list[dict], *,
                    input_text: str | None = None, instruction: str | None = None):
    for version in versions:
        assessment = version["quality_review"]
        first = assessment["iteration"] == 1
        conn.execute("""INSERT INTO draft_versions (
                        run_id,iteration,draft_id,answer,assessment,garant_report,garant_references,
                        generator_prompt_version,generator_usage,input_text,instruction,created_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (run_id, assessment["iteration"], draft_id, version["full_text"],
                      json.dumps(assessment, ensure_ascii=False),
                      json.dumps(version["garant_report"], ensure_ascii=False),
                      json.dumps(version["garant_references"], ensure_ascii=False),
                      version.get("generator_prompt_version"), json.dumps(version.get("generation_usage")),
                      input_text if first else None, instruction if first else None, s.now()))

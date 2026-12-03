"""Explicit, reviewable stages of appeal processing."""
from __future__ import annotations
import json
import logging
from datetime import datetime
from .. import ai
from ..repositories import database as s
from ..core.settings import settings
from .draft_prompt import DRAFT_PROMPT, PROMPT_VERSION
from .template_index import find_templates
from .legal_research import verify_draft

logger = logging.getLogger("uvicorn.error")

def similar_with_dates(cases: list[dict]) -> list[dict]:
    """Use the source appeal date, never the date the case was imported."""
    result = []
    for case in cases:
        stored = s.one("SELECT metadata FROM cases WHERE id=?", (case["id"],))
        metadata = json.loads((stored or case).get("metadata") or "{}")
        origin = s.one("SELECT received_at FROM appeals WHERE id=?",
                       (metadata.get("origin_appeal_id"),))
        value = (origin or {}).get("received_at") or metadata.get("received_at") or metadata.get("DATE_CREATE") or metadata.get("date")
        received_at = None
        if isinstance(value, str):
            try:
                received_at = datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()
            except ValueError:
                for pattern in ("%d.%m.%Y", "%d.%m.%Y %H:%M:%S"):
                    try:
                        received_at = datetime.strptime(value, pattern).isoformat()
                        break
                    except ValueError:
                        continue
        result.append({**case, "received_at": received_at})
    return result

TOOL_KEYS = {"work_history", "dispatch_requests", "previous_appeals", "building_info"}


def appeal(appeal_id: str) -> dict:
    row = s.one("SELECT * FROM appeals WHERE id=?", (appeal_id,))
    if not row:
        raise ValueError("Обращение не найдено")
    return row


def set_status(appeal_id: str, status: str, error: str | None = None):
    logger.info("Appeal processing: appeal_id=%s stage=%s failed=%s", appeal_id, status, bool(error))
    s.execute("UPDATE appeals SET status=?,error=?,updated_at=? WHERE id=?",
              (status, error, s.now(), appeal_id))
    s.audit(appeal_id, "stage", details={"stage": status, "error": error})


async def search(appeal_id: str) -> list[dict]:
    row = appeal(appeal_id)
    if not s.one("SELECT id FROM cases WHERE indexed_at IS NOT NULL AND embedding_model=? LIMIT 1",
                 (settings.embedding_model,)):
        s.result(appeal_id, "similar_cases", [], settings.embedding_model)
        return []
    previous_status = row["status"] if row["status"] in {
        "NEW", "READY_FOR_REVIEW", "APPROVED", "REJECTED", "CONTEXT_REQUIRED"} else "NEW"
    set_status(appeal_id, "EMBEDDING")
    vector = await ai.embed(row["text"], query=True)
    set_status(appeal_id, "RETRIEVAL")
    hits = await ai.retrieve(vector)
    cases = []
    for hit in hits:
        case = s.one("SELECT * FROM cases WHERE id=?", (hit["id"],))
        if case and case["external_id"] != row["external_id"]:
            cases.append({**case, **hit})
    ranked = similar_with_dates(cases[:5])
    s.result(appeal_id, "similar_cases", ranked, settings.embedding_model)
    set_status(appeal_id, previous_status)
    return ranked


def load_context(appeal_id: str) -> list[dict]:
    row = appeal(appeal_id)
    set_status(appeal_id, "CONTEXT_LOADING")
    raw = json.loads(row["raw_payload"])
    context = []
    for key in sorted(TOOL_KEYS):
        # Until real internal integrations are supplied, only imported facts are returned.
        value = raw.get("context", {}).get(key) if isinstance(raw.get("context"), dict) else None
        if key == "building_info" and not value and row["building_id"]:
            value = {"building_id": row["building_id"]}
        context.append({"key": key, "status": "available" if value else "missing",
                        "source": "Bitrix24 import" if value else "no connected source",
                        "data": value, "warning": None if value else "Данные отсутствуют; требуется ручная проверка"})
    s.result(appeal_id, "context", context)
    set_status(appeal_id, "CONTEXT_REQUIRED")
    return context


def assemble_draft(data: dict) -> str:
    header = "\n".join(value for value in data["header"].values() if value)
    return "\n\n".join(part.strip() for part in (
        header, data["subject"], data["body"], data["closing"] or "") if part.strip())


async def generate_draft(appeal_id: str, instruction: str = "") -> dict:
    row = appeal(appeal_id)
    context = load_context(appeal_id)
    similar = s.latest(appeal_id, "similar_cases") or []
    examples = similar[:5]
    raw = json.loads(row["raw_payload"])
    # Older imports may still carry known letterhead values under this key.
    source_fields = raw.get("template_fields") if isinstance(raw.get("template_fields"), dict) else {}
    legal_sources = raw.get("legal_sources")
    header_keys = [
        "recipient_name", "recipient_address", "outgoing_number", "outgoing_date", "sender_name", "signatory_name"]
    known_values = {**source_fields, **{key: row.get(key) for key in (
        "title", "applicant_name", "building_id", "apartment_id", "received_at") if row.get(key)}}
    header_values = {key: str(known_values[key]) for key in header_keys
                     if isinstance(known_values.get(key), (str, int, float)) and known_values[key] != ""}
    header_schema = {"type": "object", "properties": {
        key: {"type": ["string", "null"]} for key in header_keys},
        "required": header_keys, "additionalProperties": False}
    response_schema = ai.Draft.model_json_schema()
    response_schema["properties"]["header"] = header_schema
    set_status(appeal_id, "DRAFTING")
    templates = [{**item, "body": ai.llm_text(item["body"])}
                 for item in await find_templates(row["text"])]
    payload = {"appeal": {"text": ai.llm_text(row["text"]), "title": row["title"],
                          "applicant_name": ai.llm_text(row["applicant_name"] or ""),
                          "received_at": row["received_at"]},
               "legal_required": True, "templates": templates,
               "header_schema": header_schema, "header_values": header_values,
               "response_schema": response_schema,
               "drafting_task": raw.get("drafting_task") or "Подготовь ответ по существу обращения и уместное правовое обоснование.",
               "user_instruction": ai.llm_text(instruction),
               "legal_sources": legal_sources if isinstance(legal_sources, list) else [],
               "context": context,
               "similar_cases": [{"id": c["id"], "appeal_text": ai.llm_text(c["appeal_text"]),
                                  "decision_text": ai.llm_text(c["decision_text"] or "")}
                                 for c in examples]}
    parsed, usage = await ai.gigachat.structured(ai.Draft, DRAFT_PROMPT, payload)
    data = parsed.model_dump()
    data["closing_section"] = data["closing_section"] or data["closing"] or ""
    # The model returns structure; the application controls document assembly.
    data["full_text"] = assemble_draft(data)
    data["templates"] = templates
    data["generation_instruction"] = instruction
    if not instruction:
        data["instruction_warning"] = None
    allowed_cases = {c["id"] for c in examples}
    data["used_case_ids"] = [x for x in data["used_case_ids"] if x in allowed_cases]
    allowed_context = {c["key"] for c in context if c["status"] == "available"}
    data["used_context_keys"] = [x for x in data["used_context_keys"] if x in allowed_context]
    for item in context:
        if item["status"] != "available" and item["key"] not in data["missing_information"]:
            data["missing_information"].append(item["key"])
    data["legal_claims"] = list(dict.fromkeys(
        claim for value in data["legal_claims"]
        if (claim := value.strip()) and claim in data["full_text"]))
    legal_report, references = await verify_draft(data["full_text"], data["legal_claims"], {
        "appeal": payload["appeal"], "header_values": header_values, "context": context,
    })
    data["garant_report"] = legal_report
    data["legal_sources"] = [*payload["legal_sources"],
                             *[source for source in (legal_report or {}).get("sources", []) if source["text"]]]
    data["garant_references"] = references
    draft_id = s.uid()
    s.execute("INSERT INTO drafts (id,appeal_id,ai_payload,edited_text,status,reviewer,reviewed_at,created_at) VALUES (?,?,?,?,?,?,?,?)",
              (draft_id, appeal_id, json.dumps(data, ensure_ascii=False), data["full_text"],
               "PENDING", None, None, s.now()))
    s.result(appeal_id, "draft", {"draft_id": draft_id, **data}, ai.gigachat.model, PROMPT_VERSION)
    s.audit(appeal_id, "draft_generated", details={"draft_id": draft_id,
            "model": ai.gigachat.model, "usage": usage, "template_ids": [item["id"] for item in templates]})
    set_status(appeal_id, "READY_FOR_REVIEW")
    return {"draft_id": draft_id, **data}


async def create_draft(appeal_id: str, instruction: str = ""):
    try:
        await search(appeal_id)
        return await generate_draft(appeal_id, instruction)
    except Exception as exc:
        row = s.one("SELECT status FROM appeals WHERE id=?", (appeal_id,))
        if row:
            set_status(appeal_id, "ERROR", f"{row['status']}: {exc}")
        raise


async def process(appeal_id: str):
    await create_draft(appeal_id)
    return detail(appeal_id)


def detail(appeal_id: str, *, include_audit: bool = True) -> dict:
    row = appeal(appeal_id)
    row["raw_payload"] = json.loads(row["raw_payload"])
    row["legal_required"] = True
    row["similar_cases"] = similar_with_dates(s.latest(appeal_id, "similar_cases") or [])
    row["context"] = s.latest(appeal_id, "context") or []
    draft = s.one("""SELECT id,appeal_id,ai_payload,edited_text,status,reviewer,reviewed_at,created_at,document_uri
                    FROM drafts WHERE appeal_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1""", (appeal_id,))
    if draft:
        draft["chat"] = s.all_rows("SELECT id,role,content,snapshot_text,created_at FROM draft_chat WHERE draft_id=? ORDER BY rowid", (draft["id"],))
        draft["ai_payload"] = json.loads(draft["ai_payload"])
        draft["ai_payload"].pop("confidence", None)
    row["draft"] = draft
    row["audit"] = []
    if include_audit:
        row["audit"] = s.all_rows("SELECT * FROM audit WHERE appeal_id=? ORDER BY created_at DESC", (appeal_id,))
    return row

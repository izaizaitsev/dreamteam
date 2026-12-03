"""Explicit, reviewable stages of appeal processing."""
from __future__ import annotations
import asyncio
import json
import logging
from datetime import datetime
from .. import ai
from ..repositories import database as s
from ..core.settings import settings
from .draft_agents import Progress, cycle_deadline, ignore_progress, mask, run_cycle
from .draft_prompt import DRAFT_PROMPT, PROMPT_VERSION
from .draft_storage import (LATEST_DRAFT, ReviewError, clarification_history, guard_draft,
                            record_versions, set_appeal_status)
from .template_index import find_templates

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
    with s.db() as conn:
        set_appeal_status(conn, appeal_id, status, error)


async def search(appeal_id: str, *, track_status: bool = True) -> list[dict]:
    row = appeal(appeal_id)
    if not s.one("SELECT id FROM cases WHERE indexed_at IS NOT NULL AND embedding_model=? LIMIT 1",
                 (settings.embedding_model,)):
        s.result(appeal_id, "similar_cases", [], settings.embedding_model)
        return []
    previous_status = row["status"] if row["status"] in {
        "NEW", "READY_FOR_REVIEW", "APPROVED", "REJECTED", "CONTEXT_REQUIRED"} else "NEW"
    if track_status:
        set_status(appeal_id, "EMBEDDING")
    vector = await ai.embed(row["text"], query=True)
    if track_status:
        set_status(appeal_id, "RETRIEVAL")
    hits = await ai.retrieve(vector)
    cases = []
    for hit in hits:
        case = s.one("SELECT * FROM cases WHERE id=?", (hit["id"],))
        if case and case["external_id"] != row["external_id"]:
            cases.append({**case, **hit})
    ranked = similar_with_dates(cases[:5])
    s.result(appeal_id, "similar_cases", ranked, settings.embedding_model)
    if track_status:
        set_status(appeal_id, previous_status)
    return ranked


def load_context(appeal_id: str, *, track_status: bool = True) -> list[dict]:
    row = appeal(appeal_id)
    if track_status:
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
    if track_status:
        set_status(appeal_id, "CONTEXT_REQUIRED")
    return context


def assemble_draft(data: dict) -> str:
    header = "\n".join(value for value in data["header"].values() if value)
    return "\n\n".join(part.strip() for part in (
        header, data["subject"], data["body"], data["closing"] or "") if part.strip())


def draft_evidence(row: dict, raw: dict, context: list[dict], templates: list[dict],
                   examples: list[dict], instruction: str) -> dict:
    sources = raw.get("legal_sources")
    return {
        "appeal": {key: row.get(key) for key in (
            "text", "title", "applicant_name", "building_id", "apartment_id", "received_at", "due_at")},
        "history": clarification_history(row["id"]),
        "templates": templates,
        "similar_cases": [{key: case.get(key) for key in ("id", "appeal_text", "decision_text")}
                          for case in examples[:5]],
        "context": context,
        "legal_sources": sources if isinstance(sources, list) else [],
        "drafting_task": raw.get("drafting_task") or "Подготовь ответ по существу обращения и уместное правовое обоснование.",
        "user_instruction": instruction,
    }


async def generate_draft(appeal_id: str, instruction: str, expected: dict | None, deadline: float,
                         progress: Progress = ignore_progress) -> dict:
    progress("context", None)
    row = appeal(appeal_id)
    context = load_context(appeal_id, track_status=False)
    examples = (s.latest(appeal_id, "similar_cases") or [])[:5]
    raw = json.loads(row["raw_payload"])
    source_fields = raw.get("template_fields") if isinstance(raw.get("template_fields"), dict) else {}
    header_keys = [
        "recipient_name", "recipient_address", "outgoing_number", "outgoing_date", "sender_name", "signatory_name"]
    header_values = {key: str(source_fields[key]) for key in header_keys
                     if isinstance(source_fields.get(key), (str, int, float)) and source_fields[key] != ""}
    header_schema = {"type": "object", "properties": {
        key: {"type": ["string", "null"]} for key in header_keys},
        "required": header_keys, "additionalProperties": False}
    response_schema = ai.Draft.model_json_schema()
    response_schema["properties"]["header"] = header_schema
    async with asyncio.timeout_at(deadline):
        templates = [{**item, "body": ai.llm_text(item["body"])}
                     for item in await find_templates(row["text"])]
    evidence = draft_evidence(row, raw, context, templates, examples, instruction)
    evidence["header_values"] = header_values
    payload = mask({**evidence, "legal_required": True, "header_schema": header_schema,
                    "response_schema": response_schema})
    allowed_cases = {c["id"] for c in examples}
    allowed_context = {c["key"] for c in context if c["status"] == "available"}

    async def first():
        parsed, usage = await ai.gigachat.structured(ai.Draft, DRAFT_PROMPT, payload)
        data = parsed.model_dump()
        data["closing_section"] = data["closing_section"] or data["closing"] or ""
        data["full_text"] = assemble_draft(data)
        data["used_case_ids"] = [key for key in data["used_case_ids"] if key in allowed_cases]
        data["used_context_keys"] = [key for key in data["used_context_keys"] if key in allowed_context]
        data["missing_information"] = list(dict.fromkeys([
            *data["missing_information"], *(item["key"] for item in context if item["status"] != "available")]))
        return {**data, "generator_prompt_version": PROMPT_VERSION, "generation_usage": usage}

    versions = await run_cycle(first, evidence, deadline=deadline, progress=progress)
    run_id = s.uid()
    data = {**versions[0], **versions[-1], "review_run_id": run_id,
            "templates": templates, "generation_instruction": instruction}
    if not instruction:
        data["instruction_warning"] = None
    data["legal_sources"] = [*evidence["legal_sources"],
                             *[source for source in (data["garant_report"] or {}).get("sources", []) if source["text"]]]
    draft_id = s.uid()
    progress("saving", len(versions))
    with s.db() as conn:
        guard_draft(conn, appeal_id, expected)
        conn.execute("""INSERT INTO drafts (id,appeal_id,ai_payload,edited_text,status,created_at)
                        VALUES (?,?,?,?,?,?)""",
                     (draft_id, appeal_id, json.dumps(data, ensure_ascii=False), data["full_text"], "PENDING", s.now()))
        record_versions(conn, draft_id, run_id, versions, instruction=instruction)
        conn.execute("INSERT INTO results (id,appeal_id,kind,payload,model,prompt_version,created_at) VALUES (?,?,?,?,?,?,?)",
                     (s.uid(), appeal_id, "draft", json.dumps({"draft_id": draft_id, **data}, ensure_ascii=False),
                      ai.gigachat.model, data["generator_prompt_version"], s.now()))
        details = {"draft_id": draft_id, "model": ai.gigachat.model, "usage": data["generation_usage"],
                   "template_ids": [item["id"] for item in templates], "iterations": len(versions),
                   "quality_status": data["quality_review"]["status"]}
        conn.execute("INSERT INTO audit VALUES (?,?,?,?,?,?)",
                     (s.uid(), appeal_id, "draft_generated", None, json.dumps(details), s.now()))
        set_appeal_status(conn, appeal_id, "READY_FOR_REVIEW")
    return {"draft_id": draft_id, **data}


async def create_draft(appeal_id: str, instruction: str = "", *, progress: Progress = ignore_progress):
    row = appeal(appeal_id)
    if row["status"] == "RESOLVED":
        raise ReviewError(409, "Обращение уже закрыто")
    expected = s.one(LATEST_DRAFT, (appeal_id,))
    deadline = cycle_deadline()
    try:
        progress("retrieval", None)
        async with asyncio.timeout_at(deadline):
            await search(appeal_id, track_status=False)
        return await generate_draft(appeal_id, instruction, expected, deadline, progress)
    except ReviewError:
        raise
    except Exception as exc:
        with s.db() as conn:
            guard_draft(conn, appeal_id, expected)
            set_appeal_status(conn, appeal_id, "ERROR", f"Подготовка ответа: {exc}")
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

"""Appeals API routes."""
import json
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from ..services import processing as p
from ..services.draft_storage import LATEST_DRAFT, ReviewError, lock_appeal, set_appeal_status
from ..repositories import database as s
from ..services.importers import AppealImportDTO, insert_appeal
from ..services.indexing import index_case
from .dependencies import Identity, ai_failure, appeal_editor, auth, fail, identity, lawyer, workspace_user
from .draft_progress import draft_response

router = APIRouter()


class ManualAppealInput(BaseModel):
    text: str = Field(min_length=1)
    title: str | None = None
    applicant_name: str | None = None


@router.post("/api/appeals", status_code=201, dependencies=[Depends(workspace_user)])
def create_appeal(body: ManualAppealInput):
    fields = {
        "external_id": f"MANUAL-{s.uid()}",
        "source": "Вручную",
        "received_at": s.now(),
        "text": body.text,
        "title": (body.title or "").strip() or None,
        "applicant_name": (body.applicant_name or "").strip() or None,
    }
    try:
        dto = AppealImportDTO(**fields, raw_payload=fields)
    except ValidationError as exc:
        raise HTTPException(400, "Введите текст обращения") from exc
    return {"id": insert_appeal(dto, "appeal_created")}


@router.get("/api/appeals", dependencies=[Depends(auth)])
def appeals(status: str | None = None, q: str | None = None):
    query = "SELECT id,external_id,source,title,text,applicant_name,building_id,received_at,due_at,status,error FROM appeals WHERE 1=1"
    params = []
    if status:
        query += " AND status=?"; params.append(status)
    if q:
        query += " AND (LOWER(text) LIKE LOWER(?) OR LOWER(external_id) LIKE LOWER(?) OR LOWER(title) LIKE LOWER(?))"
        params.extend(["%" + q + "%"] * 3)
    query += " ORDER BY created_at DESC LIMIT 500"
    return s.all_rows(query, tuple(params))



@router.get("/api/appeals/{appeal_id}")
def detail(appeal_id: str, user: Identity = Depends(identity)):
    try:
        return p.detail(appeal_id, include_audit=not (user.browser_session and user.role == "OPERATOR"))
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc



@router.post("/api/appeals/{appeal_id}/process", dependencies=[Depends(appeal_editor)])
async def process(appeal_id: str):
    try:
        return await p.process(appeal_id)
    except ReviewError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except Exception as exc:
        ai_failure(exc)



@router.post("/api/appeals/{appeal_id}/retrieve", dependencies=[Depends(appeal_editor)])
async def retrieve(appeal_id: str):
    try:
        return await p.search(appeal_id)
    except ValueError as exc:
        fail(exc)



@router.post("/api/appeals/{appeal_id}/load-context", dependencies=[Depends(appeal_editor)])
def context(appeal_id: str):
    try:
        return p.load_context(appeal_id)
    except ValueError as exc:
        fail(exc)



class DraftGenerationInput(BaseModel):
    instruction: str = Field(default="", max_length=4000)


@router.post("/api/appeals/{appeal_id}/generate-draft", dependencies=[Depends(appeal_editor)])
async def generate(appeal_id: str, request: Request, body: DraftGenerationInput | None = None):
    async def work(progress):
        try:
            return await p.create_draft(appeal_id, body.instruction.strip() if body else "", progress=progress)
        except ReviewError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        except Exception as exc:
            ai_failure(exc)
    return await draft_response(request, work)



@router.get("/api/appeals/{appeal_id}/similar-cases", dependencies=[Depends(auth)])
def similar(appeal_id: str):
    return p.similar_with_dates(s.latest(appeal_id, "similar_cases") or [])



@router.get("/api/appeals/{appeal_id}/context", dependencies=[Depends(auth)])
def context_get(appeal_id: str):
    return s.latest(appeal_id, "context") or []



@router.get("/api/appeals/{appeal_id}/draft", dependencies=[Depends(auth)])
def draft_get(appeal_id: str):
    return p.detail(appeal_id)["draft"]



class ResolveInput(BaseModel):
    actor: str = Field(min_length=1)
    decision_file_uri: str | None = None
    index_now: bool = False



@router.post("/api/appeals/{appeal_id}/mark-resolved", dependencies=[Depends(lawyer)])
async def mark_resolved(appeal_id: str, body: ResolveInput):
    try:
        with s.db() as conn:
            status = lock_appeal(conn, appeal_id)
            row = conn.execute("SELECT * FROM appeals WHERE id=?", (appeal_id,)).fetchone()
            existing = conn.execute("SELECT id,indexed_at FROM cases WHERE external_id=?",
                                    (row["external_id"],)).fetchone()
            if status == "RESOLVED" and existing:
                return {"case_id": existing["id"], "indexed": bool(existing["indexed_at"]), "status": "RESOLVED"}
            draft = conn.execute(LATEST_DRAFT, (appeal_id,)).fetchone()
            if not draft or draft["status"] != "APPROVED":
                raise HTTPException(409, "Сначала одобрите текущий ответ")
            case_id = existing["id"] if existing else s.uid()
            category = json.loads(row["raw_payload"]).get("category_code")
            decision_file_uri = body.decision_file_uri or draft["document_uri"]
            if existing:
                conn.execute("""UPDATE cases SET appeal_text=?,decision_text=?,decision_file_uri=?,
                                category_code=?,indexed_at=NULL,updated_at=? WHERE id=?""",
                             (row["text"], draft["edited_text"], decision_file_uri, category, s.now(), case_id))
            else:
                conn.execute("INSERT INTO cases VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (case_id, row["external_id"], row["text"], draft["edited_text"], decision_file_uri,
                              category, row["source"], row["building_id"],
                              json.dumps({"origin_appeal_id": appeal_id}, ensure_ascii=False),
                              None, None, s.now(), s.now()))
            details = {"case_id": case_id, "decision_file_uri": decision_file_uri}
            conn.execute("INSERT INTO audit VALUES (?,?,?,?,?,?)",
                         (s.uid(), appeal_id, "resolved", body.actor, json.dumps(details), s.now()))
            set_appeal_status(conn, appeal_id, "RESOLVED")
    except ReviewError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    indexed = False
    if body.index_now:
        try:
            await index_case(case_id)
            indexed = True
        except Exception as exc:
            return {"case_id": case_id, "indexed": False, "status": "RESOLVED",
                    "index_error": str(exc)}
    return {"case_id": case_id, "indexed": indexed, "status": "RESOLVED"}

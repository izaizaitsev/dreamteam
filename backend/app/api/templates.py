"""Word response example library."""
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel

from ..core.settings import settings
from ..repositories import database as s
from ..services import template_index
from ..services.template_documents import DOCX_MEDIA_TYPE, MAX_DOCUMENT_BYTES, read_template
from .dependencies import ai_failure, auth, workspace_user

router = APIRouter()
TEMPLATES_PER_PAGE = 5


class TemplateName(BaseModel):
    name: str


def validate_name(name: str) -> str:
    name = name.strip()
    if not 1 <= len(name) <= 255:
        raise HTTPException(400, "Название должно содержать от 1 до 255 символов")
    return name


@router.get("/api/templates", dependencies=[Depends(auth)])
def templates(page: int | None = Query(default=None, ge=1)):
    query = f"""SELECT id,name,filename,body,created_at,
                       COALESCE({template_index.CURRENT_INDEX}, FALSE) AS indexed
                FROM response_templates ORDER BY created_at DESC,id"""
    params: tuple[str | int, ...] = (settings.embedding_model,)
    with s.db(snapshot=page is not None) as conn:
        if page is not None:
            total = conn.execute("SELECT COUNT(*) AS total FROM response_templates").fetchone()["total"]
            pages = max(1, (total + TEMPLATES_PER_PAGE - 1) // TEMPLATES_PER_PAGE)
            page = min(page, pages)
            query += " LIMIT ? OFFSET ?"
            params += (TEMPLATES_PER_PAGE, (page - 1) * TEMPLATES_PER_PAGE)
        items = [{**row, "indexed": bool(row["indexed"])} for row in conn.execute(query, params)]
    if page is None:
        return items
    return {"items": items, "total": total, "page": page, "pages": pages}


@router.post("/api/templates", status_code=201, dependencies=[Depends(workspace_user)])
async def upload_template(file: UploadFile = File(...), name: str | None = Form(None),
                          index_now: bool = Form(True)):
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not filename.lower().endswith(".docx"):
        raise HTTPException(400, "Нужен файл .docx")
    content = await file.read(MAX_DOCUMENT_BYTES + 1)
    if len(content) > MAX_DOCUMENT_BYTES:
        raise HTTPException(413, "Файл больше 10 МБ")
    try:
        title, body = await run_in_threadpool(read_template, content)
    except Exception as exc:
        raise HTTPException(400, "Не удалось прочитать Word-файл") from exc
    if not body:
        raise HTTPException(400, "В Word-файле нет текста")
    name = validate_name(name if name is not None else (title or filename[:-5])[:255])

    template_id = s.uid()
    s.execute("INSERT INTO response_templates (id,name,filename,body,document,created_at) VALUES (?,?,?,?,?,?)",
              (template_id, name, filename, body, content, s.now()))
    s.audit(None, "template_uploaded", details={"template_id": template_id})
    indexed = False
    index_error = None
    if index_now:
        try:
            await template_index.index_template(template_id)
            indexed = True
        except Exception as exc:
            index_error = str(exc)
    return {"id": template_id, "name": name, "indexed": indexed, "index_error": index_error}


@router.put("/api/templates/{template_id}", dependencies=[Depends(workspace_user)])
def rename_template(template_id: str, body: TemplateName):
    name = validate_name(body.name)
    with s.db() as conn:
        changed = conn.execute("UPDATE response_templates SET name=? WHERE id=?", (name, template_id))
        if changed.rowcount != 1:
            raise HTTPException(404, "Шаблон не найден")
    s.audit(None, "template_renamed", details={"template_id": template_id})
    return {"id": template_id, "name": name}


@router.get("/api/templates/{template_id}/file", dependencies=[Depends(auth)])
def download_template(template_id: str):
    row = s.one("SELECT filename,document FROM response_templates WHERE id=?", (template_id,))
    if not row:
        raise HTTPException(404, "Шаблон не найден")
    filename = quote(row["filename"], safe="")
    return Response(row["document"], media_type=DOCX_MEDIA_TYPE,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"})


@router.post("/api/templates/{template_id}/index", dependencies=[Depends(workspace_user)])
async def index_template(template_id: str):
    if not s.one("SELECT id FROM response_templates WHERE id=?", (template_id,)):
        raise HTTPException(404, "Шаблон не найден")
    try:
        await template_index.index_template(template_id)
    except Exception as exc:
        ai_failure(exc)
    return {"id": template_id, "indexed": True}


@router.delete("/api/templates/{template_id}", dependencies=[Depends(workspace_user)])
async def remove_template(template_id: str):
    try:
        await template_index.delete_template(template_id)
    except ValueError as exc:
        raise HTTPException(404, "Шаблон не найден") from exc
    except Exception as exc:
        ai_failure(exc)
    s.audit(None, "template_deleted", details={"template_id": template_id})
    return {"id": template_id}

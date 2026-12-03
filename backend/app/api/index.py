"""Index API routes."""
from fastapi import APIRouter, Depends
from .. import ai
from ..repositories import database as s
from ..services.indexing import index_case
from ..services import template_index
from ..core.settings import settings
from .dependencies import auth, ai_failure, workspace_user

router = APIRouter()


@router.get("/api/index/status", dependencies=[Depends(auth)])
def index_status():
    result = s.one("SELECT COUNT(*) AS total, SUM(CASE WHEN indexed_at IS NOT NULL AND embedding_model=? THEN 1 ELSE 0 END) AS indexed FROM cases", (settings.embedding_model,))
    result["pending"] = result["total"] - (result["indexed"] or 0)
    templates = s.one(
        f"""SELECT COUNT(*) AS total,
                   COUNT(CASE WHEN {template_index.CURRENT_INDEX} THEN 1 END) AS indexed
            FROM response_templates""", (settings.embedding_model,))
    templates["pending"] = templates["total"] - templates["indexed"]
    result["templates"] = templates
    return result



async def index_pending_cases():
    cases = s.all_rows("SELECT id FROM cases WHERE indexed_at IS NULL OR embedding_model IS NULL OR embedding_model!=?", (settings.embedding_model,))
    report = {"total": len(cases), "indexed": 0, "errors": []}
    for case in cases:
        try:
            await index_case(case["id"])
            report["indexed"] += 1
        except Exception as exc:
            report["errors"].append({"id": case["id"], "message": str(exc)})
    return report


@router.post("/api/index/upsert", dependencies=[Depends(workspace_user)])
async def index_upsert():
    report = await index_pending_cases()
    report["templates"] = await template_index.index_templates()
    return report



@router.post("/api/index/rebuild", dependencies=[Depends(workspace_user)])
async def index_rebuild():
    try:
        await ai.delete_collection()
        s.execute("UPDATE cases SET indexed_at=NULL")
        report = await index_pending_cases()
        report["templates"] = await template_index.index_templates(rebuild=True)
        return report
    except Exception as exc:
        ai_failure(exc)

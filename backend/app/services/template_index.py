"""Index and retrieve complete Word response examples."""
import asyncio

from ..core.settings import settings
from ..integrations.embedding import embed
from ..integrations.vector_store import (
    TEMPLATE_COLLECTION, delete_collection, delete_template_point, search_points, upsert_point,
)
from ..repositories import database as s

_index_lock = asyncio.Lock()
CURRENT_INDEX = "indexed_at IS NOT NULL AND embedding_model=? AND indexed_name=name"


async def index_template(template_id: str):
    async with _index_lock:
        await _index_template(template_id)


async def _index_template(template_id: str):
    template = s.one("SELECT name,body FROM response_templates WHERE id=?", (template_id,))
    if not template:
        raise ValueError("Шаблон не найден")
    vector = await embed(f"{template['name']}\n\n{template['body']}")
    await upsert_point(TEMPLATE_COLLECTION, template_id, vector)
    s.execute("UPDATE response_templates SET indexed_at=?,embedding_model=?,indexed_name=? WHERE id=?",
              (s.now(), settings.embedding_model, template["name"], template_id))


async def index_templates(*, rebuild: bool = False) -> dict:
    async with _index_lock:
        if rebuild:
            s.execute("UPDATE response_templates SET indexed_at=NULL")
            await delete_collection(TEMPLATE_COLLECTION)
        rows = s.all_rows(
            f"SELECT id FROM response_templates WHERE NOT COALESCE({CURRENT_INDEX}, FALSE) ORDER BY created_at,id",
            (settings.embedding_model,))
        report = {"total": len(rows), "indexed": 0, "errors": []}
        for row in rows:
            try:
                await _index_template(row["id"])
                report["indexed"] += 1
            except Exception as exc:
                report["errors"].append({"id": row["id"], "message": str(exc)})
        return report


async def delete_template(template_id: str):
    async with _index_lock:
        with s.db() as conn:
            result = conn.execute("UPDATE response_templates SET indexed_at=NULL WHERE id=?", (template_id,))
            if result.rowcount != 1:
                raise ValueError("Шаблон не найден")
        await delete_template_point(template_id)
        s.execute("DELETE FROM response_templates WHERE id=?", (template_id,))


async def find_templates(text: str) -> list[dict]:
    query = f"SELECT id FROM response_templates WHERE {CURRENT_INDEX}"
    params = (settings.embedding_model,)
    if not s.one(query + " LIMIT 1", params):
        return []
    vector = await embed(text, query=True, instruction=(
        "Given a Russian resident appeal, retrieve relevant example response documents"))
    async with _index_lock:
        rows = s.all_rows(query, params)
        if not rows:
            return []
        hits = await search_points(TEMPLATE_COLLECTION, vector, 2, [row["id"] for row in rows])
        templates = []
        for hit in hits:
            template = s.one("SELECT id,name,body FROM response_templates WHERE id=?", (hit["id"],))
            if template:
                templates.append(template)
        return templates

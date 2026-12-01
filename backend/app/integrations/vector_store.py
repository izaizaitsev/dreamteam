"""Qdrant vector index adapter."""
import httpx
from ..core.settings import settings
from .embedding import embed

COLLECTION = "resolved_appeals"
TEMPLATE_COLLECTION = "response_templates"


def qheaders() -> dict:
    return {"api-key": settings.qdrant_key} if settings.qdrant_key else {}



async def ensure_collection(size: int, collection: str = COLLECTION):
    async with httpx.AsyncClient(timeout=30, headers=qheaders()) as client:
        url = f"{settings.qdrant_url.rstrip('/')}/collections/{collection}"
        response = await client.get(url)
        if response.status_code == 404:
            response = await client.put(url, json={"vectors": {"size": size, "distance": "Cosine"}})
            response.raise_for_status()
        else:
            response.raise_for_status()
            actual = response.json()["result"]["config"]["params"]["vectors"]["size"]
            if actual != size:
                raise ValueError(f"Размерность индекса {actual}, embedding {size}; нужен rebuild")



async def delete_collection(collection: str = COLLECTION):
    async with httpx.AsyncClient(timeout=30, headers=qheaders()) as client:
        response = await client.delete(f"{settings.qdrant_url.rstrip('/')}/collections/{collection}")
        if response.status_code != 404:
            response.raise_for_status()



async def upsert_case(case: dict):
    vector = await embed(case["appeal_text"])
    await upsert_point(COLLECTION, case["id"], vector, {"external_id": case["external_id"]})


async def upsert_point(collection: str, point_id: str, vector: list[float], payload: dict | None = None):
    await ensure_collection(len(vector), collection)
    async with httpx.AsyncClient(timeout=60, headers=qheaders()) as client:
        response = await client.put(
            f"{settings.qdrant_url.rstrip('/')}/collections/{collection}/points?wait=true",
            json={"points": [{"id": point_id, "vector": vector, "payload": payload or {}}]})
        response.raise_for_status()



async def delete_template_point(template_id: str):
    async with httpx.AsyncClient(timeout=30, headers=qheaders()) as client:
        response = await client.post(
            f"{settings.qdrant_url.rstrip('/')}/collections/{TEMPLATE_COLLECTION}/points/delete?wait=true",
            json={"points": [template_id]})
        if response.status_code != 404:
            response.raise_for_status()


async def retrieve(vector: list[float]) -> list[dict]:
    return await search_points(COLLECTION, vector, max(5, settings.retrieval_top_k))


async def search_points(collection: str, vector: list[float], limit: int,
                        point_ids: list[str] | None = None) -> list[dict]:
    query = {"vector": vector, "limit": limit}
    if point_ids is not None:
        query["filter"] = {"must": [{"has_id": point_ids}]}
    async with httpx.AsyncClient(timeout=30, headers=qheaders()) as client:
        response = await client.post(
            f"{settings.qdrant_url.rstrip('/')}/collections/{collection}/points/search",
            json=query)
        if response.status_code == 404:
            return []
        response.raise_for_status()
        return [{"id": point["id"], "retrieval_score": point["score"]}
                for point in response.json()["result"]]

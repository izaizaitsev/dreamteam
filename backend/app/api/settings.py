"""Settings API routes."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from typing import Literal
from ..integrations.generation_profile import public_profile, save_profile
from .. import ai
from ..repositories import database as s
from ..core.settings import settings
from ..integrations.credentials import gigachat_key, save_gigachat_key, embedding_key, save_embedding_key
from .dependencies import admin

router = APIRouter()


class GigaChatKeyInput(BaseModel):
    auth_key: str | None = Field(default=None, min_length=16, max_length=8192)
    provider: Literal["oauth", "cloudru"] | None = None
    api_key: str | None = Field(default=None, max_length=8192)


class EmbeddingKeyInput(BaseModel):
    api_key: str = Field(min_length=16)



@router.get("/api/settings/gigachat", dependencies=[Depends(admin)])
def gigachat_settings():
    return public_profile()



@router.put("/api/settings/gigachat", dependencies=[Depends(admin)])
async def put_gigachat_settings(body: GigaChatKeyInput):
    from fastapi import HTTPException
    try:
        save_profile(body.provider or public_profile()["provider"], body.api_key)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if body.auth_key is not None:
        save_gigachat_key(body.auth_key)
    async with ai.gigachat.lock:
        ai.gigachat.token = None
        ai.gigachat.expires_at = 0
    s.audit(None, "gigachat_key_updated", details={"source": "web_settings", "provider": public_profile()["provider"]})
    return public_profile()


@router.get("/api/settings/embedding", dependencies=[Depends(admin)])
def embedding_settings():
    return {"configured": bool(embedding_key()), "model": settings.embedding_model}


@router.put("/api/settings/embedding", dependencies=[Depends(admin)])
def put_embedding_settings(body: EmbeddingKeyInput):
    save_embedding_key(body.api_key)
    s.audit(None, "embedding_key_updated", details={"source": "web_settings"})
    return {"configured": True, "model": settings.embedding_model}


class GarantInput(BaseModel):
    enabled: bool
    token: str | None = Field(default=None, max_length=8192)


@router.get("/api/settings/garant", dependencies=[Depends(admin)])
def garant_settings():
    from ..integrations.garant_settings import public_settings
    return public_settings()


@router.put("/api/settings/garant", dependencies=[Depends(admin)])
def put_garant_settings(body: GarantInput):
    from fastapi import HTTPException
    from ..integrations.garant_settings import update_settings
    try:
        result = update_settings(body.enabled, body.token)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    s.audit(None, "garant_settings_updated", details={"enabled": body.enabled})
    return result


class GarantLimit(BaseModel):
    title: str
    value: int
    names: list[str]


@router.get("/api/settings/garant/limits", dependencies=[Depends(admin)], response_model=list[GarantLimit])
async def garant_limits():
    from fastapi import HTTPException
    from pydantic import TypeAdapter, ValidationError
    from ..integrations.garant import GarantClient, GarantError
    from ..integrations.garant_settings import read_settings
    token = read_settings()["token"]
    if not token:
        raise HTTPException(400, "Сначала сохраните токен Гаранта")
    try:
        result = await GarantClient(token).limits()
        return TypeAdapter(list[GarantLimit]).validate_python(result)
    except GarantError as exc:
        raise HTTPException(502, str(exc)) from exc
    except ValidationError:
        raise HTTPException(502, "Гарант: неожиданный формат лимитов") from None

"""Health and public configuration routes."""
from fastapi import APIRouter, Depends
from ..repositories import database as repository
from ..core.settings import settings
from ..integrations.credentials import gigachat_key, embedding_key
from .dependencies import auth
from ..integrations.generation_profile import public_profile

router = APIRouter()


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/health/db", dependencies=[Depends(auth)])
def health_db():
    return {"status": "ok", "appeals": repository.one("SELECT COUNT(*) AS n FROM appeals")["n"]}


@router.get("/health/gigachat", dependencies=[Depends(auth)])
def health_gigachat():
    return public_profile()


@router.get("/health/embedding", dependencies=[Depends(auth)])
def health_embedding():
    return {"status": "configured" if embedding_key() else "unavailable",
            "model": settings.embedding_model}


@router.get("/api/config", dependencies=[Depends(auth)])
def config():
    return {"embedding_model": settings.embedding_model,
            "embedding_configured": bool(embedding_key()),
            "gigachat_model": public_profile()["model"],
            "gigachat_configured": public_profile()["configured"]}


@router.get("/api/me")
def me(role: str = Depends(auth)):
    return {"role": role}

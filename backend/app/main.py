"""FastAPI composition root."""
from contextlib import asynccontextmanager
from fastapi import FastAPI
from .repositories import database as storage
from .api import auth, system, settings, imports, appeals, drafts, templates, index, audit
from .core.sessions import init_sessions
from .core.settings import settings as app_settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not 1 <= app_settings.draft_review_timeout_seconds <= 780:
        raise RuntimeError("DRAFT_REVIEW_TIMEOUT_SECONDS must be between 1 and 780")
    if app_settings.draft_review_max_tokens <= 0:
        raise RuntimeError("DRAFT_REVIEW_MAX_TOKENS must be positive")
    storage.init_db()
    init_sessions()
    yield


app = FastAPI(title="DreamTeam", lifespan=lifespan)
for module in (auth, system, settings, imports, appeals, drafts, templates, index, audit):
    app.include_router(module.router)

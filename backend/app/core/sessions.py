"""Opaque, revocable browser sessions."""
import hashlib
import time
from typing import Literal
from .settings import settings
from ..repositories import database as storage

COOKIE_NAME = "dreamteam_session"
SessionRole = Literal["ADMIN", "OPERATOR"]


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def credential_version(role: SessionRole) -> str:
    if role == "OPERATOR":
        return token_hash(f"OPERATOR\0{settings.operator_username}\0{settings.admin_password}")
    # Preserve the credential version of existing administrator sessions.
    return token_hash(f"{settings.admin_username}\0{settings.admin_password}")


def init_sessions():
    if not settings.admin_password or len(settings.admin_password) < 12:
        raise RuntimeError("Set ADMIN_PASSWORD to at least 12 characters before starting the application")
    if settings.session_ttl_seconds <= 0:
        raise RuntimeError("SESSION_TTL_SECONDS must be positive")
    if not settings.operator_username or settings.operator_username == settings.admin_username:
        raise RuntimeError("OPERATOR_USERNAME must be nonempty and differ from ADMIN_USERNAME")


def session_role(token: str | None) -> SessionRole | None:
    if not token or not settings.admin_password:
        return None
    session = storage.one(
        "SELECT credential_version FROM admin_sessions WHERE token_hash=? AND expires_at>?",
        (token_hash(token), int(time.time())),
    )
    if session:
        for role in ("ADMIN", "OPERATOR"):
            if session["credential_version"] == credential_version(role):
                return role
    return None

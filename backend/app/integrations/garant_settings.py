"""Persistent Garant credentials; secrets never leave the admin write endpoint."""
import json
from pathlib import Path
from ..core.settings import settings
from .credentials import save_key


def read_settings():
    path = Path(settings.garant_settings_path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"enabled": False, "token": ""}


def public_settings():
    data = read_settings()
    return {"enabled": data["enabled"], "configured": bool(data["token"])}


def update_settings(enabled: bool, token: str | None):
    data = read_settings()
    if token is not None:
        data["token"] = token.strip()
    if enabled and not data["token"]:
        raise ValueError("Введите токен Гаранта перед включением")
    data["enabled"] = enabled
    save_key(settings.garant_settings_path, json.dumps(data), ".garant-")
    return public_settings()

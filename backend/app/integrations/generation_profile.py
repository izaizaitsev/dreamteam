"""Persistent generation provider selection; Cloud.ru supports a dedicated or embedding key."""
import json
from pathlib import Path
from ..core.settings import settings
from .credentials import embedding_key, gigachat_key, save_key

CLOUD_MODEL = "GigaChat/GigaChat-3-Pro"
CLOUD_URL = "https://foundation-models.api.cloud.ru/v1"


def profile_path():
    return Path(settings.database_path).parent / "generation_provider.json"


def profile():
    path = profile_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"provider": "oauth", "api_key": ""}


def cloud_key(data=None):
    return (data if data is not None else profile()).get("api_key", "") or embedding_key()


def public_profile():
    data = profile()
    cloud = data["provider"] == "cloudru"
    return {"provider": data["provider"], "model": CLOUD_MODEL if cloud else settings.gigachat_model,
            "configured": bool(cloud_key(data) if cloud else gigachat_key()),
            "oauth_configured": bool(gigachat_key()), "cloud_configured": bool(cloud_key(data)),
            "cloud_uses_embedding_key": not bool(data.get("api_key"))}


def save_profile(provider, api_key=None):
    data = profile()
    data["provider"] = provider
    if api_key is not None:
        data["api_key"] = api_key.strip()
    if provider == "cloudru" and not cloud_key(data):
        raise ValueError("Введите API-ключ Cloud.ru или сохраните ключ embedding")
    save_key(str(profile_path()), json.dumps(data), ".generation-")
    return public_profile()

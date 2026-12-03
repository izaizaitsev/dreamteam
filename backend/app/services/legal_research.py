"""Check a generated draft against current excerpts retrieved from Garant."""
import re
from html import unescape
from datetime import datetime, timezone
from ..integrations.garant import GarantClient, GarantError
from ..integrations.garant_settings import read_settings


def plain(value):
    return unescape(re.sub(r"<[^>]+>", " ", value))[:12000]


async def collect(query):
    config = read_settings()
    if not config["enabled"]:
        return None
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "sources": [], "warnings": [],
              "notice": "Проверка правовых утверждений черновика по доступным фрагментам Гаранта. "
                        "Полноту проверки и применимость норм оценивает юрист."}
    client = GarantClient(config["token"])
    try:
        found = await client.search(query[:2000])
        for doc in found.get("documents", [])[:2]:
            topic = int(doc["topic"])
            info = await client.info(topic)
            editions = await client.redactions(topic)
            current = [e for e in editions if e.get("status") == "rs_Actual" and not e.get("notSure")]
            source = {"topic": topic, "name": doc["name"], "url": f"https://internet.garant.ru/#/document/{topic}",
                      "status": info.get("status"), "active": info.get("active"),
                      "chdate": info.get("chdate"), "redactions": editions, "text": ""}
            report["sources"].append(source)
            if not current or str(info.get("status") or "").strip().lower() != "действующие":
                report["warnings"].append(f"Требуется ручная проверка статуса/редакции: {doc['name']}")
                continue
            snippets = await client.snippets(topic, query[:2000])
            for snippet in snippets.get("snippets", [])[:1]:
                entry = int(snippet["entry"])
                block = await client.block(topic, entry)
                source["text"] = plain(block.get("text", ""))
                source["url"] += f"/entry/{entry}"
        if not any(s["text"] for s in report["sources"]):
            report["warnings"].append("Подтверждённые тексты действующих норм не получены; точные ссылки требуют проверки.")
    except (GarantError, AttributeError, KeyError, TypeError, ValueError):
        report["check_failed"] = True
        report["warnings"].append("Проверка Гаранта не завершена: проверьте доступ, токен и лимиты. Требуется проверка юристом.")
    return report

"""Transactional application storage."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from ..core.settings import settings
from . import postgres


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def uid() -> str:
    return str(uuid.uuid4())


SCHEMA = """
CREATE TABLE IF NOT EXISTS appeals (
 id TEXT PRIMARY KEY, external_id TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
 title TEXT, text TEXT NOT NULL, applicant_name TEXT, applicant_type TEXT,
 building_id TEXT, apartment_id TEXT, received_at TEXT, due_at TEXT,
 bitrix_status TEXT, raw_payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'NEW',
 error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cases (
 id TEXT PRIMARY KEY, external_id TEXT NOT NULL UNIQUE, appeal_text TEXT NOT NULL,
 decision_text TEXT, decision_file_uri TEXT, category_code TEXT, source TEXT,
 building_id TEXT, metadata TEXT NOT NULL, indexed_at TEXT, embedding_model TEXT,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS response_templates (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, filename TEXT NOT NULL,
 body TEXT NOT NULL, document BLOB NOT NULL,
 indexed_at TEXT, embedding_model TEXT, created_at TEXT NOT NULL, indexed_name TEXT
);
CREATE TABLE IF NOT EXISTS results (
 id TEXT PRIMARY KEY, appeal_id TEXT NOT NULL, kind TEXT NOT NULL,
 payload TEXT NOT NULL, model TEXT, prompt_version TEXT,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS results_appeal_kind ON results(appeal_id,kind,created_at);
CREATE TABLE IF NOT EXISTS drafts (
 id TEXT PRIMARY KEY, appeal_id TEXT NOT NULL, ai_payload TEXT NOT NULL,
 edited_text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
 reviewer TEXT, reviewed_at TEXT, created_at TEXT NOT NULL,
 document_uri TEXT
);
CREATE INDEX IF NOT EXISTS drafts_appeal ON drafts(appeal_id,created_at);
CREATE TABLE IF NOT EXISTS draft_versions (
 run_id TEXT NOT NULL, iteration INTEGER NOT NULL, draft_id TEXT NOT NULL REFERENCES drafts(id),
 answer TEXT NOT NULL, assessment TEXT NOT NULL, garant_report TEXT, garant_references TEXT NOT NULL,
 generator_prompt_version TEXT, generator_usage TEXT, input_text TEXT, instruction TEXT,
 created_at TEXT NOT NULL, PRIMARY KEY (run_id,iteration)
);
CREATE INDEX IF NOT EXISTS draft_versions_draft ON draft_versions(draft_id,created_at);
CREATE TABLE IF NOT EXISTS draft_chat (
 id TEXT PRIMARY KEY, draft_id TEXT NOT NULL REFERENCES drafts(id),
 role TEXT NOT NULL CHECK(role IN ('user','assistant')), content TEXT NOT NULL,
 snapshot_text TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS draft_chat_draft ON draft_chat(draft_id,created_at);
CREATE TABLE IF NOT EXISTS audit (
 id TEXT PRIMARY KEY, appeal_id TEXT, action TEXT NOT NULL,
 actor TEXT, details TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_appeal ON audit(appeal_id,created_at);
CREATE TABLE IF NOT EXISTS admin_sessions (
 token_hash TEXT PRIMARY KEY, expires_at BIGINT NOT NULL, credential_version TEXT NOT NULL
);
"""


@contextmanager
def db(*, snapshot: bool = False):
    database_url = getattr(settings, "database_url", "")
    database_host = getattr(settings, "database_host", "")
    if database_url or database_host:
        with postgres.connect(database_url, database_host) as conn:
            if snapshot:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            yield conn
        return
    path = Path(settings.database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        if snapshot:
            conn.execute("BEGIN")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with db() as conn:
        if isinstance(conn, postgres.Connection):
            postgres.initialize(conn, SCHEMA, Path(settings.database_path))
            return
        conn.executescript(SCHEMA)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(drafts)")}
        if "document_uri" not in columns:
            conn.execute("ALTER TABLE drafts ADD COLUMN document_uri TEXT")
        template_columns = {row[1] for row in conn.execute("PRAGMA table_info(response_templates)")}
        if "indexed_name" not in template_columns:
            conn.execute("ALTER TABLE response_templates ADD COLUMN indexed_name TEXT")


def one(query: str, params: tuple = ()) -> dict | None:
    with db() as conn:
        row = conn.execute(query, params).fetchone()
        return dict(row) if row else None


def all_rows(query: str, params: tuple = ()) -> list[dict]:
    with db() as conn:
        return [dict(row) for row in conn.execute(query, params).fetchall()]


def execute(query: str, params: tuple = ()):
    with db() as conn:
        conn.execute(query, params)


def result(appeal_id: str, kind: str, payload: object, model: str | None = None,
           prompt_version: str | None = None):
    with db() as conn:
        conn.execute("INSERT INTO results (id,appeal_id,kind,payload,model,prompt_version,created_at) VALUES (?,?,?,?,?,?,?)",
                     (uid(), appeal_id, kind, json.dumps(payload, ensure_ascii=False),
                      model, prompt_version, now()))


def latest(appeal_id: str, kind: str) -> dict | None:
    row = one("SELECT payload FROM results WHERE appeal_id=? AND kind=? ORDER BY created_at DESC,rowid DESC LIMIT 1",
              (appeal_id, kind))
    return json.loads(row["payload"]) if row else None


def audit(appeal_id: str | None, action: str, actor: str | None = None, details: object = None):
    execute("INSERT INTO audit VALUES (?,?,?,?,?,?)",
            (uid(), appeal_id, action, actor, json.dumps(details or {}, ensure_ascii=False), now()))

"""PostgreSQL queries and the one-time import of the previous SQLite store."""
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

TABLES = ("appeals", "cases", "response_templates", "templates", "results",
          "drafts", "draft_versions", "draft_chat", "audit", "admin_sessions")
ORDERED_TABLES = ("results", "drafts", "draft_chat")


class Connection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement: str, params: tuple = ()):
        # Repository statements use SQLite-style placeholders in both backends.
        return self.connection.execute(statement.replace("?", "%s"), params)


@contextmanager
def connect(url: str, host: str):
    import psycopg
    from psycopg.rows import dict_row

    params = {"host": host} if host and not url else {}
    with psycopg.connect(url, row_factory=dict_row, connect_timeout=10, **params) as connection:
        yield Connection(connection)


def initialize(conn: Connection, schema: str, source: Path):
    from psycopg import sql

    conn.execute("SELECT pg_advisory_xact_lock(194010851)")
    schema = schema.replace(" BLOB ", " BYTEA ")
    # Preserve the SQLite insertion order used to break timestamp ties.
    for table in ORDERED_TABLES:
        marker = f"CREATE TABLE IF NOT EXISTS {table} ("
        schema = schema.replace(marker, marker + "\n rowid BIGINT GENERATED ALWAYS AS IDENTITY,")
    for statement in schema.split(";"):
        if statement.strip():
            conn.execute(statement)
    conn.execute("""CREATE TABLE IF NOT EXISTS templates (
        id TEXT PRIMARY KEY, code TEXT NOT NULL, name TEXT NOT NULL, category_code TEXT,
        body TEXT NOT NULL, required_context TEXT NOT NULL DEFAULT '[]',
        active INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, UNIQUE(code,version)
    )""")
    conn.execute("CREATE TABLE IF NOT EXISTS storage_migrations (name TEXT PRIMARY KEY)")
    if not source.is_file() or conn.execute(
        "SELECT name FROM storage_migrations WHERE name=?", ("sqlite_import",)
    ).fetchone():
        return

    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as legacy:
        legacy.execute("BEGIN")
        tables = {row[0] for row in legacy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in TABLES:
            if table not in tables:
                continue
            rows = legacy.execute(f"SELECT * FROM {table} ORDER BY rowid")
            columns = sql.SQL(", ").join(sql.Identifier(column[0]) for column in rows.description)
            placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in rows.description)
            insert = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(sql.Identifier(table), columns, placeholders)
            with conn.connection.cursor() as cursor:
                while batch := rows.fetchmany(100):
                    cursor.executemany(insert, batch)
    conn.execute("INSERT INTO storage_migrations (name) VALUES (?)", ("sqlite_import",))

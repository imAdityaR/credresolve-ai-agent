import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = Path(__file__).resolve().with_name("platform.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    classification TEXT,
    classification_reason TEXT,
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    role TEXT NOT NULL,
    user_role TEXT,
    content TEXT NOT NULL,
    model_used TEXT,
    latency_ms INTEGER,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS prds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    title TEXT NOT NULL,
    content_json TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'DRAFT',
    conflicts_json TEXT NOT NULL DEFAULT '[]',
    approved_by TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(session_id)
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    title TEXT NOT NULL,
    type TEXT NOT NULL,
    status TEXT NOT NULL,
    pr_url TEXT,
    escalation_notes TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT REFERENCES sessions(id),
    action TEXT NOT NULL,
    tool_name TEXT,
    input_json TEXT NOT NULL DEFAULT '{}',
    output_summary TEXT NOT NULL DEFAULT '',
    user_role TEXT,
    latency_ms INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sandbox_patch_backups (
    filename TEXT PRIMARY KEY,
    original_content TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sandbox_patch_state (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    had_preexisting_tracked_edits INTEGER NOT NULL
);
"""


def initialize_database(path: Path | None = None) -> None:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.executescript(SCHEMA)
    finally:
        connection.close()


@contextmanager
def get_connection(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    path = path or DB_PATH
    initialize_database(path)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def encode_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def log_audit(
    session_id: str | None,
    action: str,
    tool_name: str | None,
    input_data: Any,
    output_summary: str,
    user_role: str | None = None,
    latency_ms: int | None = None,
) -> None:
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO audit_logs
               (session_id, action, tool_name, input_json, output_summary, user_role, latency_ms)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (session_id, action, tool_name, encode_json(input_data), output_summary, user_role, latency_ms),
        )

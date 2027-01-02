"""SQLite storage: schema, connections, settings and prompts.

Every thread gets its own connection, so the functions can be called from the
event loop, from FastAPI's thread pool and from worker threads at once. The
database path is looked up on every call, never cached at import time.
"""

import copy
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator

from . import config, defaults

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  page_count INTEGER NOT NULL,
  preprocess TEXT,
  missing INTEGER NOT NULL DEFAULT 0,
  added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  page_number INTEGER NOT NULL,
  source_file TEXT NOT NULL,
  source_index INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'new',
  current_version_id INTEGER,
  version_seq INTEGER NOT NULL DEFAULT 0,
  style TEXT NOT NULL DEFAULT '',
  is_example INTEGER NOT NULL DEFAULT 0,
  preprocess TEXT,
  missing INTEGER NOT NULL DEFAULT 0,
  fingerprint TEXT,  -- of the scan, see imaging.fingerprints
  file_size INTEGER,  -- of source_file when it was last read
  file_mtime INTEGER,
  UNIQUE (document_id, page_number)
);
CREATE INDEX IF NOT EXISTS pages_document_status ON pages(document_id, status);
CREATE INDEX IF NOT EXISTS pages_status ON pages(status);
CREATE INDEX IF NOT EXISTS pages_example ON pages(is_example, status);
CREATE INDEX IF NOT EXISTS pages_style ON pages(style);

CREATE TABLE IF NOT EXISTS prompts (
  id INTEGER PRIMARY KEY,
  text TEXT NOT NULL,
  created_at TEXT NOT NULL
);

-- AUTOINCREMENT: the id of a deleted version or job is never handed out again.
CREATE TABLE IF NOT EXISTS versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  number INTEGER NOT NULL,
  source TEXT NOT NULL,
  text TEXT NOT NULL,
  original_text TEXT NOT NULL,
  model TEXT,
  prompt_id INTEGER REFERENCES prompts(id),
  params TEXT,
  example_page_ids TEXT,
  usage TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (page_id, number)
);

CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  status TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  version_id INTEGER,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  batch INTEGER NOT NULL DEFAULT 0,
  batch_id INTEGER,
  facts TEXT
);
CREATE TABLE IF NOT EXISTS batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  token TEXT NOT NULL UNIQUE,
  name TEXT,
  status TEXT NOT NULL,
  model TEXT NOT NULL,
  files TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  sent_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS jobs_page ON jobs(page_id, id);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, priority DESC, id);
"""

# Columns that were added after the first release, for databases made before.
_ADDED_COLUMNS = {
    "jobs": {"batch": "INTEGER NOT NULL DEFAULT 0", "batch_id": "INTEGER", "facts": "TEXT"},
    "pages": {"fingerprint": "TEXT", "file_size": "INTEGER", "file_mtime": "INTEGER"},
}

_local = threading.local()


def now() -> str:
    """The current UTC time as an ISO string with a trailing Z."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def connect() -> sqlite3.Connection:
    """This thread's connection to the current database."""
    path = str(config.db_path())
    conn = getattr(_local, "conn", None)
    if conn is not None and _local.path == path:
        return conn
    if conn is not None:
        conn.close()
        _local.conn = None
    config.data_dir().mkdir(parents=True, exist_ok=True)
    # isolation_level=None: transactions are started explicitly by tx().
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA journal_mode = WAL")
    # Every commit is on disk before it returns, so a power cut loses no transcription.
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA foreign_keys = ON")
    _local.conn, _local.path = conn, path
    return conn


def checkpoint() -> None:
    """Move all work into the main file. Until then the latest changes are in
    the file next to it, and a copy of the main file alone would lack them."""
    try:
        connect().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass  # nothing is lost: the other file is read at the next start


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    """A write transaction. A nested call joins the outer transaction."""
    conn = connect()
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def init() -> None:
    """Create the schema and the first prompt. Safe to call repeatedly."""
    connect().executescript(SCHEMA)
    with tx() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        conn.execute("CREATE INDEX IF NOT EXISTS jobs_batch ON jobs(batch_id)")
        if conn.execute("SELECT 1 FROM prompts LIMIT 1").fetchone() is None:
            conn.execute("INSERT INTO prompts (text, created_at) VALUES (?, ?)",
                         (defaults.DEFAULT_PROMPT, now()))


def all_rows(sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
    return connect().execute(sql, tuple(args)).fetchall()


def one_row(sql: str, args: Iterable = ()) -> sqlite3.Row | None:
    return connect().execute(sql, tuple(args)).fetchone()


def dumps(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def loads(value: str | None, default: Any = None) -> Any:
    return default if value is None else json.loads(value)


# --- Settings and prompts ---------------------------------------------------

def get_settings() -> dict:
    """The default settings overlaid with the stored ones."""
    settings = copy.deepcopy(defaults.DEFAULT_SETTINGS)
    for row in all_rows("SELECT key, value FROM settings"):
        key, value = row["key"], json.loads(row["value"])
        if key == "preprocess":
            settings["preprocess"].update(value)
        elif key in settings:
            settings[key] = value
    return settings


def save_settings(values: dict) -> None:
    """Store already validated settings."""
    with tx() as conn:
        conn.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            [(key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()])


def active_prompt() -> sqlite3.Row:
    return one_row("SELECT * FROM prompts ORDER BY id DESC LIMIT 1")


def save_prompt(text: str) -> None:
    """Make `text` the active prompt. Does nothing when it is already active."""
    with tx() as conn:
        if active_prompt()["text"] != text:
            conn.execute("INSERT INTO prompts (text, created_at) VALUES (?, ?)", (text, now()))

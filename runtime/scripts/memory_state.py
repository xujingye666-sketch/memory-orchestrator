"""The Runtime's own state: one SQLite database outside the Vault, plus a JSONL event log.

Nothing here is a fact about the user's work; losing it only resets session
numbers, read bases, the alerts and the derived search indexes and vectors, and lets the scheduled run archive
incognito sessions whose transcripts are still there.  The raw archive beside it is another matter: see memory_raw.
"""
from __future__ import annotations

import contextlib
import ctypes
import datetime as dt
import json
import os
import sqlite3
import tempfile
import time
from collections.abc import Generator, Iterable, Iterator
from compression import zstd
from pathlib import Path
from typing import Any

import memory_config as config

SCHEMA_VERSION = 9
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session TEXT PRIMARY KEY,          -- actor:session_id
    project_id TEXT NOT NULL,
    number INTEGER NOT NULL,           -- this project's n-th session
    started_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reads (     -- the committed blob a session last read, for write conflicts
    session TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    blob TEXT NOT NULL,
    PRIMARY KEY (session, rel_path)
);
CREATE TABLE IF NOT EXISTS events (    -- writes, nudges, injected 话题 待办, pointers and their expansion, retrieves, incognito marks
    session TEXT NOT NULL,
    kind TEXT NOT NULL,
    item TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_session ON events (session, kind);
DROP TABLE IF EXISTS summaries;       -- from when sessions were summarized into 日志
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS units (     -- derived search index, rebuilt from the Vault
    rel_path TEXT NOT NULL,
    part TEXT NOT NULL,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,                -- 现状 or 待办
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    sha TEXT NOT NULL,
    PRIMARY KEY (rel_path, part)
);
CREATE TABLE IF NOT EXISTS vectors (model TEXT NOT NULL, sha TEXT NOT NULL, vector BLOB NOT NULL, PRIMARY KEY (model, sha));
CREATE TABLE IF NOT EXISTS archive_sources ( -- the transcript version last copied to the raw archive
    session TEXT PRIMARY KEY,          -- host:session_id
    modified REAL NOT NULL,
    size INTEGER NOT NULL
);
-- Derived from the raw archive and rebuilt on schema upgrade.
DROP TABLE IF EXISTS raw_files;
DROP TABLE IF EXISTS raw_chunks;
DROP TABLE IF EXISTS raw_terms;
DROP TABLE IF EXISTS raw_links;
CREATE TABLE raw_files (
    session TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    cwd TEXT NOT NULL,
    assigned TEXT NOT NULL DEFAULT '',  -- the project the session was put under by hand, '' for its directory's
    project_id TEXT NOT NULL,           -- a nested session's is its root's
    title TEXT NOT NULL DEFAULT '',
    started TEXT NOT NULL DEFAULT '',
    last_active TEXT NOT NULL DEFAULT '',
    turns INTEGER NOT NULL DEFAULT 0,
    parent TEXT NOT NULL DEFAULT '',    -- the session that started this one, '' for the user's own or one unclaimed
    role TEXT NOT NULL DEFAULT '',      -- '' for the user's own, else subagent, delegate or side
    profile TEXT NOT NULL DEFAULT '{}'  -- JSON: models, tools, tokens, skills, files, commands, errors
);
CREATE TABLE raw_chunks (
    id INTEGER PRIMARY KEY,
    session TEXT NOT NULL,
    seq INTEGER NOT NULL,
    turn INTEGER NOT NULL DEFAULT 0,    -- the chunk's turn in the session, from 0 (the default keeps an older Runtime able to write)
    day TEXT NOT NULL,
    text TEXT NOT NULL,
    sha TEXT NOT NULL,
    UNIQUE (session, seq)
);
CREATE TABLE raw_links (parent TEXT NOT NULL, child TEXT NOT NULL, PRIMARY KEY (parent, child)); -- delegated tasks a session's output named
CREATE VIRTUAL TABLE raw_terms USING fts5(terms, tokenize='unicode61');
"""


def now() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


def local_time(stamp: float) -> str:
    """An epoch time as the user reads it in alerts."""
    return dt.datetime.fromtimestamp(stamp).strftime("%m-%d %H:%M")


def awake_seconds() -> float:
    """Seconds the machine has been awake since it booted: time asleep does not count."""
    if os.name != "nt":
        return time.monotonic()
    interrupt_time = ctypes.c_ulonglong()
    ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(interrupt_time))
    return interrupt_time.value / 10_000_000


def parse_time(value: str) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)).astimezone(dt.UTC)


def connect() -> sqlite3.Connection:
    path = config.state_root() / "state.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    return conn


SESSION_UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def session_key(actor: str, session_id: str = "") -> str:
    """actor:session_id; without an explicit id, the host session this process runs in ('' for none, as for a human)."""
    if not session_id and (host := config.HOSTS.get(actor)):
        session_id = os.environ.get(host.session_variable, "").strip()
    return f"{actor}:{session_id}" if session_id else ""


def short_id(session: str) -> str:
    """The 8 characters of a session id that pointers and commit messages carry.

    The end, not the start: Codex ids are time-ordered (UUIDv7), so their first 8
    characters are a timestamp shared by every session begun within about a minute.
    """
    return session.split(":", 1)[-1][-8:]


def json_lines(lines: Iterable[str], needles: tuple[str, ...] = ()) -> Iterator[dict]:
    """The JSON objects among lines; with needles, only lines containing one of them are parsed."""
    for line in lines:
        if needles and not any(needle in line for needle in needles):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def jsonl_records(path: Path, needles: tuple[str, ...] = ()) -> Iterator[dict]:
    """The JSON objects of a host transcript, plain or zstd-compressed (.zst)."""
    opened = zstd.open(path, "rt", encoding="utf-8", errors="replace") if path.suffix == ".zst" else \
        path.open("r", encoding="utf-8", errors="replace")
    with opened as handle:
        yield from json_lines(handle, needles)


def epoch_ms(value: Any) -> dt.datetime | None:
    return dt.datetime.fromtimestamp(value / 1000, dt.UTC) if isinstance(value, int) else None


def record_time(record: dict, *fallbacks: dict) -> dt.datetime | None:
    for source in (record, *fallbacks):
        if source.get("timestamp"):
            return parse_time(str(source["timestamp"]))
    return None


# ---- sessions ----------------------------------------------------------------


def start_session(conn: sqlite3.Connection, session: str, project_id: str) -> int:
    """This session's number within its project; a resumed session keeps its number."""
    row = conn.execute("SELECT number FROM sessions WHERE session=?", (session,)).fetchone()
    if row:
        return int(row["number"])
    conn.commit()
    # Counting and inserting in one write transaction: two sessions opening at once get different numbers.
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        row = conn.execute("SELECT number FROM sessions WHERE session=?", (session,)).fetchone()
        if row:
            return int(row["number"])
        number = session_count(conn, project_id) + 1
        conn.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (session, project_id, number, now()))
    return number


def started(conn: sqlite3.Connection, session: str) -> bool:
    """Whether the session has been opened with its project's brief."""
    return conn.execute("SELECT 1 FROM sessions WHERE session=?", (session,)).fetchone() is not None


def mark_incognito(conn: sqlite3.Connection, session: str) -> None:
    """Keep the session out of memory for good: no brief, pointers, nudges, archive or memoryctl."""
    add_event(conn, session, "incognito")


def is_incognito(conn: sqlite3.Connection, session: str) -> bool:
    return bool(session) and has_event(conn, session, "incognito")


def incognito_sessions(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT DISTINCT session FROM events WHERE kind='incognito'")}


def session_count(conn: sqlite3.Connection, project_id: str) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM sessions WHERE project_id=?", (project_id,)).fetchone()[0])


def record_read(conn: sqlite3.Connection, session: str, rel_path: str, blob: str) -> None:
    if session:
        conn.execute("INSERT OR REPLACE INTO reads VALUES (?, ?, ?)", (session, rel_path, blob))
        conn.commit()


def read_base(conn: sqlite3.Connection, session: str, rel_path: str) -> str | None:
    row = conn.execute("SELECT blob FROM reads WHERE session=? AND rel_path=?", (session, rel_path)).fetchone()
    return None if row is None else str(row["blob"])


def add_event(conn: sqlite3.Connection, session: str, kind: str, item: str = "") -> None:
    conn.execute("INSERT INTO events VALUES (?, ?, ?, ?)", (session, kind, item, now()))
    conn.commit()


def add_event_once(conn: sqlite3.Connection, session: str, kind: str, item: str) -> bool:
    """Record the first event for this kind and item across all sessions."""
    cursor = conn.execute(
        "INSERT INTO events SELECT ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM events WHERE kind=? AND item=?)",
        (session, kind, item, now(), kind, item),
    )
    conn.commit()
    return cursor.rowcount == 1


def events(conn: sqlite3.Connection, session: str, kind: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT item, at FROM events WHERE session=? AND kind=? ORDER BY at", (session, kind)).fetchall()


def has_event(conn: sqlite3.Connection, session: str, kind: str) -> bool:
    return conn.execute("SELECT 1 FROM events WHERE session=? AND kind=? LIMIT 1", (session, kind)).fetchone() is not None


def has_item(conn: sqlite3.Connection, kind: str, item: str) -> bool:
    return conn.execute("SELECT 1 FROM events WHERE kind=? AND item=? LIMIT 1", (kind, item)).fetchone() is not None


def last_event_time(conn: sqlite3.Connection, session: str, kinds: tuple[str, ...]) -> dt.datetime | None:
    marks = ",".join("?" for _ in kinds)
    row = conn.execute(f"SELECT MAX(at) FROM events WHERE session=? AND kind IN ({marks})", (session, *kinds)).fetchone()
    return parse_time(row[0]) if row and row[0] else None


def get_setting(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return str(row["value"]) if row else ""


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
    conn.commit()


# ---- logging and locking ---------------------------------------------------------


LOG_MAX_BYTES = 2 << 20


def log(name: str, record: dict[str, Any]) -> bool:
    """Append one line to logs/<name>.jsonl, never raising; whether it was written.

    Windows does not make appends atomic, so concurrent writers take a lock.  A
    journal past LOG_MAX_BYTES becomes <name>.old.jsonl, replacing the older one.
    """
    path = config.state_root() / "logs" / f"{name}.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with lock(f"log-{name}", timeout=5):  # past the timeout, a possibly torn line beats none
            if path.is_file() and path.stat().st_size > LOG_MAX_BYTES:
                with contextlib.suppress(OSError):  # a reader holding it open: rotate next time
                    os.replace(path, path.with_suffix(".old.jsonl"))
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"time": now(), **record}, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        return False
    return True


@contextlib.contextmanager
def lock(name: str, timeout: float = 30.0) -> Generator[bool]:
    """An exclusive process lock; yields False when it could not be taken in time."""
    with config.file_lock(config.state_root() / "locks" / f"{name}.lock", timeout) as locked:
        yield locked


def transcript_path(value: str) -> Path | None:
    path = Path(os.path.expandvars(value)).expanduser() if value else None
    return path if path and path.is_file() else None


def replace_file(path: Path, content: bytes | None) -> None:
    """Replace a file atomically or remove it when its snapshot is absent."""
    if content is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete_on_close=False) as scratch:
        scratch.write(content)
        scratch.close()
        os.replace(scratch.name, path)

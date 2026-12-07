"""Read Google Antigravity conversations and turn its hook payloads into the common shape.

Each conversation keeps `brain/<conversation id>/.system_generated/logs/transcript_full.jsonl`
under the Antigravity data directory: one step per line (`step_index`, `source`, `type`,
`created_at`, `content`, and for model steps `tool_calls` and token counts).  The
transcript names no working directory and no parent; Antigravity keeps those per
conversation in `conversation_summaries.db` beside it.
"""
from __future__ import annotations

import contextlib
import functools
import json
import re
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import memory_config as config

TRANSCRIPT = Path(".system_generated") / "logs" / "transcript_full.jsonl"
USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\n?(.*?)\n?</USER_REQUEST>", re.DOTALL)
METADATA_RE = re.compile(r"<ADDITIONAL_METADATA>\n?(.*?)\n?</ADDITIONAL_METADATA>", re.DOTALL)
QUOTE_BLOCK_RE = re.compile(r"@\[Quote\] is a \[Text Block\]:\r?\n(.*?)(?=\r?\n\r?\n@\[[^\]]+\] is a \[|\Z)", re.DOTALL)


def transcripts() -> list[Path]:
    return sorted((config.antigravity_home() / "brain").glob(f"*/{TRANSCRIPT.as_posix()}"))


def transcript_path(conversation: str) -> Path:
    return config.antigravity_home() / "brain" / conversation / TRANSCRIPT


def conversation_id(path: Path) -> str:
    return path.parents[2].name


@contextlib.contextmanager
def _ro_db(path: Path):
    try:
        with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
            yield conn
    except sqlite3.Error as exc:
        raise OSError(f"{path}: {exc}") from exc


def _has_parents_table(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversation_parents'").fetchone())


def rows(where: str = "", params: tuple = ()) -> list[dict[str, Any]]:
    """Rows of conversation_summaries.db; OSError when Antigravity's database cannot be read."""
    path = config.antigravity_home() / "conversation_summaries.db"
    if not path.is_file():
        return []
    with _ro_db(path) as conn:
        conn.row_factory = sqlite3.Row
        columns = "conversation_id, workspace_uris, parent_conversation_id, nesting_depth"
        return [dict(row) for row in conn.execute(f"SELECT {columns} FROM conversation_summaries {where}", params)]


@functools.cache  # one scheduled run reads it once
def summaries() -> dict[str, dict[str, Any]]:
    return {row["conversation_id"]: row for row in rows()}


@functools.cache  # one scheduled run reads it once
def parents() -> dict[str, str]:
    """Rows of conversation_parents; OSError when Antigravity's database cannot be read."""
    path = config.antigravity_home() / "conversation_summaries.db"
    if not path.is_file():
        return {}
    with _ro_db(path) as conn:
        if not _has_parents_table(conn):
            return {}
        return {str(cid): str(pid) for cid, pid in conn.execute("SELECT conversation_id, parent_id FROM conversation_parents")}


def _root_in(conversation: str, parent_map: dict[str, str]) -> str:
    """Follow conversation_parents links to the top ancestor, '' if none or cyclic."""
    if conversation not in parent_map:
        return ""
    seen = {conversation}
    current = conversation
    while parent := parent_map.get(current, ""):
        if parent in seen:
            return ""
        seen.add(parent)
        current = parent
    return current if current != conversation else ""


def root_conversation(conversation: str) -> str:
    """Top ancestor conversation id for a side-thread, '' otherwise or if unreadable."""
    with contextlib.suppress(OSError):
        return _root_in(conversation, parents())
    return ""


def summary(conversation: str) -> dict[str, Any]:
    """One conversation's row, {} when it is missing or unreadable (what a hook needs)."""
    with contextlib.suppress(OSError):
        return next(iter(rows("WHERE conversation_id=?", (conversation,))), {})
    return {}


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while pos < len(data):
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return value, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")
    raise ValueError("truncated varint")


def _proto_is_subagent(blob: bytes) -> bool:
    """Check TrajectoryMetadata proto fields: 5=parent_conversation_id (bytes), 17=nesting_depth (varint)."""
    pos = 0
    end = len(blob)
    try:
        while pos < end:
            tag, pos = _varint(blob, pos)
            field, wire = tag >> 3, tag & 7
            if field == 0:
                return False
            if wire == 0:
                val, pos = _varint(blob, pos)
                if field == 17 and val > 0:
                    return True
            elif wire == 1:
                pos += 8
            elif wire == 2:
                length, pos = _varint(blob, pos)
                if pos + length > end:
                    return False
                if field == 5 and length > 0:
                    return True
                pos += length
            elif wire == 5:
                pos += 4
            else:
                return False
    except ValueError:
        return False
    return False


def _conversation_is_subagent(conversation: str) -> bool:
    """Fallback when conversation_summaries.db has not caught up with a newly started subagent."""
    if not conversation or "/" in conversation or "\\" in conversation or ".." in conversation:
        return False
    path = config.antigravity_home() / "conversations" / f"{conversation}.db"
    if not path.is_file():
        return False
    with contextlib.suppress(OSError), _ro_db(path) as conn:
        row = conn.execute("SELECT data FROM trajectory_metadata_blob LIMIT 1").fetchone()
        return bool(row and isinstance(row[0], (bytes, bytearray, memoryview)) and _proto_is_subagent(bytes(row[0])))
    return False


def _row_is_subagent(row: dict[str, Any]) -> bool:
    return bool(row.get("parent_conversation_id") or row.get("nesting_depth"))


def is_subagent(conversation: str) -> bool:
    """Whether a hook's conversation is a subagent (Quote side-threads are not, so they keep pointers)."""
    if not conversation:
        return False
    if row := summary(conversation):
        return _row_is_subagent(row)
    return _conversation_is_subagent(conversation)


def is_root(conversation: str) -> bool:
    """Whether a transcript should be archived as its own session (excludes subagents and side-threads)."""
    if conversation in parents():
        return False
    row = summaries().get(conversation)
    if row is not None:
        return not _row_is_subagent(row)
    return not _conversation_is_subagent(conversation)


@functools.cache
def _side_children() -> dict[str, list[Path]]:
    parent_map = parents()
    grouped: dict[str, list[Path]] = {}
    for cid in sorted(parent_map):
        if root := _root_in(cid, parent_map):
            path = transcript_path(cid)
            if path.is_file():
                grouped.setdefault(root, []).append(path)
    return grouped


def side_transcripts(conversation: str) -> list[Path]:
    return _side_children().get(conversation, [])


def workspace(row: dict[str, Any]) -> str:
    """The conversation's first workspace folder, '' for a conversation outside any."""
    try:
        uris = json.loads(row.get("workspace_uris") or "[]")
    except ValueError:
        return ""
    for uri in uris if isinstance(uris, list) else ():
        parsed = urlparse(str(uri))
        if parsed.scheme == "file":
            # file:///d%3A/dir: the path after the leading slash is the drive path.
            return str(Path(unquote(parsed.path).lstrip("/")))
    return ""


def user_text(content: str) -> str:
    """What the user typed: Antigravity wraps it in <USER_REQUEST> beside metadata of its own."""
    match = USER_REQUEST_RE.search(content)
    text = match.group(1) if match else content
    if "@[Quote]" in text and (meta := METADATA_RE.search(content)):
        quotes = iter(QUOTE_BLOCK_RE.findall(meta.group(1)))
        text = re.sub(r"@\[Quote\]", lambda m: f"「{q}」" if (q := next(quotes, "").strip()) else m.group(0), text)
    return text


def hook_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """An Antigravity hook payload in the keys the hooks read (Claude Code's)."""
    workspaces = payload.get("workspacePaths")
    if not isinstance(workspaces, list):
        workspaces = []
    common = {
        "session_id": str(payload.get("conversationId") or ""),
        "cwd": str(payload.get("cwd") or next((str(path) for path in workspaces if path), "")),
        "transcript_path": str(payload.get("transcriptPath") or ""),
        "stop_hook_active": payload.get("continuationActive") is True,
    }
    # PreInvocation runs before every model call of a turn; only the first one carries a new message.
    if payload.get("invocationNum") == 0:
        common["prompt"] = str(payload.get("lastUserInput") or "")
        if root := root_conversation(common["session_id"]):
            common["root_session_id"] = root
    return common

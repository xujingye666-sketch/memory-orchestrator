"""Read DeepSeek Harness (DSH) session logs.

Each session is `sessions/<encoded cwd>/<session id>/session.v4.jsonl.zstd` under the
DSH home: zstd-compressed JSONL events, the first one the session header.  Hooks get
no transcript path, so they find the log by session id.
"""
from __future__ import annotations

import json
import re
import struct
from collections.abc import Iterator
from compression import zstd
from pathlib import Path

import memory_config as config
import memory_state as state

LOG_NAME = "session.v4.jsonl.zstd"
BRIDGE = "@deepseek-ai/dsh-hooks-claude-code"
SESSION_ID_RE = re.compile(r"(?:session-)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def logs() -> list[Path]:
    return sorted((config.dsh_home() / "sessions").glob(f"*/session-*/{LOG_NAME}"))


def log_path(session_id: str) -> Path | None:
    if not SESSION_ID_RE.fullmatch(session_id):
        return None
    return next((config.dsh_home() / "sessions").glob(f"*/{session_id}/{LOG_NAME}"), None)


def installed_version() -> str:
    """The installed DSH's version, from the package.json inside its app.asar; '' without DSH."""
    try:
        with (config.dsh_app() / "resources" / "app.asar").open("rb") as handle:
            # Asar: a 16-byte prefix whose last field is the length of the JSON file index that follows.
            _, header_size, _, index_size = struct.unpack("<IIII", handle.read(16))
            entry = json.loads(handle.read(index_size))["files"]["package.json"]
            handle.seek(8 + header_size + int(entry["offset"]))
            return str(json.loads(handle.read(int(entry["size"])))["version"])
    except (OSError, ValueError, KeyError, TypeError, struct.error):
        return ""


def bridge_version() -> str:
    """The hook bridge version setup put into the desktop profile; it must equal the DSH version."""
    try:
        manifest = json.loads((config.dsh_home() / "profiles" / config.dsh_profile() / "package.json").read_text(encoding="utf-8"))
        return str(manifest["dependencies"][BRIDGE])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def header(path: Path) -> dict:
    """The log's session header; decompresses only up to it."""
    decompressor, head = zstd.ZstdDecompressor(), b""
    try:
        with path.open("rb") as handle:
            while b"\n" not in head and not decompressor.eof and (chunk := handle.read(1 << 16)):
                head += decompressor.decompress(chunk)
    except zstd.ZstdError:
        return {}
    return next(state.json_lines(head.decode("utf-8", errors="replace").splitlines()[:1]), {})


def is_subagent(path: Path) -> bool:
    return bool(header(path).get("delegationDepth"))


def fork_origin(path: Path) -> str:
    """The session a user forked this one from ('' for one of its own): a fork starts with a copy of its origin's events."""
    found = header(path)
    return str(found.get("parentSession") or "") if found.get("isSeeded") and not found.get("delegationDepth") else ""


def last_turn(path: Path) -> float:
    """When the session's last turn began, in epoch seconds, 0 for none; closing a session appends to its log too."""
    times = [event.get("time") for event in events(path, ('"turn/start"',)) if event.get("type") == "turn/start"]
    return max((t for t in times if isinstance(t, (int, float))), default=0) / 1000


def events(path: Path, needles: tuple[str, ...] = ()) -> Iterator[dict]:
    """The log's events, the header first; a frame still being written yields what it holds so far."""
    data = path.read_bytes()
    text = bytearray()
    while data:
        decompressor = zstd.ZstdDecompressor()
        try:
            text += decompressor.decompress(data)
        except zstd.ZstdError:
            break
        if not decompressor.eof:
            break
        data = decompressor.unused_data
    yield from state.json_lines(text.decode("utf-8", errors="replace").splitlines(), needles)

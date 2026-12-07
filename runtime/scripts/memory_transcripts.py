"""Find the hosts' transcripts and read them into conversations, without injected context or host notices."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import memory_antigravity as antigravity
import memory_config as config
import memory_dsh as dsh
import memory_state as state

# Injected context, not something the user typed.
CODEX_INJECTED_PREFIXES = ("# AGENTS.md", "<environment_context>", "<user_instructions>",
                           "<permissions instructions>", "<collaboration_mode>", "<turn_aborted>",
                           "<codex_internal_context ")
CLAUDE_TAG_RE = re.compile(r"<(system-reminder|local-command-[a-z]+|command-[a-z]+)>.*?</\1>", re.DOTALL)
CLAUDE_MESSAGE_MARKERS = ('"type":"user"', '"type":"assistant"')
CLAUDE_SESSION_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PASTE_TAG_RE = re.compile(r"</?pasted_content[^>]*>")
# Antigravity can take hours to list a conversation in conversation_summaries.db.
NOT_LISTED_HOURS = 24


class NotReady(Exception):
    """A session its host has not finished writing down; the next run tries again, and nothing is wrong yet."""


USER = "用户"
ASSISTANT = "助手"
COMMAND = "命令"
ERROR = "报错"
# What a host sends as a user message without the user having said it, besides a compaction summary.
CLAUDE_NOTICE_PREFIXES = ("<task-notification", "<side-sessions-event", "<ci-monitor-event")
# Claude Code writes this as a user message when the user stops it.
INTERRUPTED = "[Request interrupted"
COMMAND_CHARS = 300
ERROR_CHARS = 400
CODEX_DELEGATE_SOURCE = "codex-delegate"
SHELL_TOOLS = ("Bash", "PowerShell", "pwsh", "bash", "shell", "shell_command", "exec", "exec_command")
# Antigravity's shell tool, whose result is text after the call.
ANTIGRAVITY_SHELL = "run_command"
EXIT_CODE_RE = re.compile(r"Command exited with code (-?\d+)")
CODEX_EXIT_CODE_RE = re.compile(r"(?:Exit code:|Process exited with code)\s*(-?\d+)")


@dataclass
class Transcript:
    host: str
    session_id: str
    path: Path
    # The session a Claude Code fork was copied from; the fork is archived as part of it.
    origin: str = ""

    @property
    def key(self) -> str:
        return f"{self.host}:{self.session_id}"

    @property
    def archive_key(self) -> str:
        return f"{self.host}:{self.origin or self.session_id}"

    def version(self) -> tuple[float, int]:
        stat = self.path.stat()
        mtime, size = stat.st_mtime, stat.st_size
        if self.host == "antigravity":
            for side in antigravity.side_transcripts(self.session_id):
                with contextlib.suppress(OSError):
                    side_stat = side.stat()
                    mtime = max(mtime, side_stat.st_mtime)
                    size += side_stat.st_size
        return mtime, size


def find_transcripts() -> list[Transcript]:
    """The transcripts of the hosts setup wired to memory: an unticked host's sessions stay out of the archive."""
    wired = set(config.hosts())
    found = []
    if "claude" in wired:
        found += [Transcript("claude", path.stem, path, claude_origin(path)) for path in (config.claude_home() / "projects").glob("*/*.jsonl")]
    if "codex" in wired:
        codex = config.codex_home()
        for directory in (codex / "sessions", codex / "archived_sessions"):
            for path in directory.rglob("rollout-*.jsonl"):
                match = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$", path.name)
                if match:
                    found.append(Transcript("codex", match.group(1), path))
    if "dsh" in wired:
        found.extend(Transcript("dsh", path.parent.name, path) for path in dsh.logs())
    if "antigravity" in wired:
        found.extend(Transcript("antigravity", antigravity.conversation_id(path), path) for path in antigravity.transcripts())
    return found


@dataclass
class Session:
    cwd: str
    started: dt.datetime | None
    # What the raw archive keeps: {kind, text, at}, with no notices and with commands and errors.
    entries: list[dict] = field(default_factory=list)


def as_object(value: object) -> dict:
    """A JSON object from a host's record, {} when the field is missing or has another shape."""
    return value if isinstance(value, dict) else {}


def text_blocks(content, kinds: tuple[str, ...]) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(str(block.get("text") or "") for block in content if isinstance(block, dict) and block.get("type") in kinds)


def add_entry(session: Session, kind: str, text: str, at: dt.datetime | None) -> None:
    text = text.strip()
    if text:
        session.entries.append({"kind": kind, "text": text, "at": at.isoformat() if at else ""})


def add_command(session: Session, command: str, at: dt.datetime | None) -> None:
    add_entry(session, COMMAND, command.strip()[:COMMAND_CHARS], at)


def add_error(session: Session, text: str, at: dt.datetime | None) -> None:
    add_entry(session, ERROR, text.strip()[-ERROR_CHARS:], at)


def claude_origin(path: Path) -> str:
    """The session a Claude Code transcript was forked from, '' for one of its own.

    A fork starts as a copy of its origin's lines, which keep the origin's sessionId."""
    with contextlib.suppress(OSError):
        for record in state.jsonl_records(path, CLAUDE_MESSAGE_MARKERS):
            if record.get("type") in ("user", "assistant") and (first := str(record.get("sessionId") or "")):
                # The id names an archive file, so only an id shaped like Claude Code's own is taken.
                return first if first != path.stem and CLAUDE_SESSION_RE.fullmatch(first) else ""
    return ""


def read_claude(path: Path) -> Session:
    session = Session("", None)
    for record in state.jsonl_records(path, CLAUDE_MESSAGE_MARKERS):
        session.cwd = session.cwd or str(record.get("cwd") or "")
        session.started = session.started or state.record_time(record)
        if record.get("isSidechain") or record.get("isMeta") or record.get("type") not in ("user", "assistant"):
            continue
        at = state.record_time(record)
        message = as_object(record.get("message"))
        content = message.get("content")
        text = text_blocks(content, ("text",))
        if record["type"] == "user":
            text = PASTE_TAG_RE.sub("", CLAUDE_TAG_RE.sub("", text)).strip()
            if not record.get("isCompactSummary") and not text.startswith(CLAUDE_NOTICE_PREFIXES):
                add_entry(session, USER, text, at)
        else:
            add_entry(session, ASSISTANT, text, at)
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") in SHELL_TOOLS and isinstance(block.get("input"), dict):
                add_command(session, str(block["input"].get("command") or ""), at)
            elif block.get("type") == "tool_result" and block.get("is_error"):
                add_error(session, text_blocks(block.get("content"), ("text",)), at)
    return session


def codex_json_errors(text: str) -> list[str]:
    """Extract failing command outputs from a Codex JSON tool result (single dict or settled list)."""
    try:
        parsed = json.loads(text)
    except ValueError:
        return []
    items = parsed if isinstance(parsed, list) else [parsed]
    errors: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        body = item.get("value") if isinstance(item.get("value"), dict) else item
        meta = as_object(body.get("metadata"))
        code = body.get("exit_code", meta.get("exit_code"))
        if isinstance(code, int) and not isinstance(code, bool) and code != 0:
            errors.append(str(body.get("output") or f"exit_code={code}"))
    return errors


def codex_error(output) -> str:
    """Error text of a Codex shell tool output, '' when it succeeded."""
    blocks = [output] if isinstance(output, str) else [
        str(block.get("text") or "") for block in output
        if isinstance(block, dict) and block.get("type") in ("input_text", "output_text", "text")
    ] if isinstance(output, list) else []
    errors = [err for block in blocks for err in codex_json_errors(block.strip())]
    if errors:
        return "\n".join(errors)
    joined = "\n".join(block for block in blocks if block).strip()
    if not joined:
        return ""
    if joined.startswith(("Script failed", "Command failed")):
        return joined
    if (match := CODEX_EXIT_CODE_RE.search(joined)) and match.group(1) != "0":
        return joined
    return ""


def read_codex(path: Path) -> Session:
    session = Session("", None)
    shell_calls: set[str] = set()
    for record in state.jsonl_records(path, ('"session_meta"', '"response_item"')):
        payload = as_object(record.get("payload"))
        at = state.record_time(record)
        kind = payload.get("type")
        if record.get("type") == "session_meta" and not session.cwd:
            # A resumed or forked rollout repeats session_meta; the first one describes this thread.
            session.cwd = str(payload.get("cwd") or "")
            session.started = state.record_time(payload, record)
        elif record.get("type") != "response_item":
            continue
        elif kind == "message" and payload.get("role") in ("user", "assistant"):
            text = text_blocks(payload.get("content"), ("input_text", "output_text")).strip()
            if payload["role"] == "user" and text.startswith(CODEX_INJECTED_PREFIXES):
                continue
            add_entry(session, USER if payload["role"] == "user" else ASSISTANT, text, at)
        elif kind in ("custom_tool_call", "function_call") and payload.get("name") in SHELL_TOOLS:
            if call_id := str(payload.get("call_id") or ""):
                shell_calls.add(call_id)
            cmd = str(payload.get("input") or "") if kind == "custom_tool_call" else tool_command(payload.get("arguments"))
            add_command(session, cmd, at)
        elif (kind in ("custom_tool_call_output", "function_call_output")
              and str(payload.get("call_id") or "") in shell_calls
              and (error := codex_error(payload.get("output")))):
            add_error(session, error, at)
    return session


def tool_command(arguments) -> str:
    """The command in a tool call's JSON arguments, or the arguments as they are."""
    try:
        parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
    except ValueError:
        return str(arguments or "")
    return str(parsed.get("command") or parsed.get("cmd") or "") if isinstance(parsed, dict) else str(arguments or "")


def read_dsh(path: Path) -> Session:
    session = Session("", None)
    for record in dsh.events(path):
        data = as_object(record.get("data"))
        at = state.epoch_ms(record.get("time"))
        if record.get("type") == "session":  # the header
            session.cwd = str(record.get("cwd") or "")
            session.started = state.epoch_ms(record.get("createdAt"))
        elif record.get("type") == "user/message" and isinstance(data.get("source"), dict) and data["source"].get("kind") == "user":
            # Other user/message kinds are context DSH or a hook injected.
            add_entry(session, USER, text_blocks(data.get("content"), ("text",)), at)
        elif record.get("type") == "assistant/message" and isinstance(data.get("message"), dict):
            add_entry(session, ASSISTANT, text_blocks(data["message"].get("content"), ("text",)), at)
        elif record.get("type") == "tool/ptc-dispatch" and data.get("name") in SHELL_TOOLS:
            # What code-mode calls ran; the outer tool/call holds only the script around them.
            add_command(session, tool_command(data.get("arguments")), at)
            if data.get("isError"):
                add_error(session, text_blocks(data.get("content"), ("text",)), at)
    return session


def _antigravity_entries(path: Path) -> tuple[dt.datetime | None, list[dict]]:
    session = Session("", None)
    shell_call = False
    for record in state.jsonl_records(path):
        at = state.parse_time(str(record.get("created_at") or ""))
        session.started = session.started or at
        content = str(record.get("content") or "")
        kind = record.get("type")
        if kind == "USER_INPUT" and record.get("source") == "USER_EXPLICIT":
            # SYSTEM_MESSAGE steps are what Antigravity or a hook injected.
            add_entry(session, USER, antigravity.user_text(content), at)
            shell_call = False
        elif kind == "PLANNER_RESPONSE":
            add_entry(session, ASSISTANT, content, at)
            commands = [call.get("args") for call in record.get("tool_calls") or ()
                        if isinstance(call, dict) and call.get("name") == ANTIGRAVITY_SHELL]
            for args in commands:
                add_command(session, str(args.get("CommandLine") or "") if isinstance(args, dict) else "", at)
            shell_call = bool(commands)
        elif kind == "GENERIC":
            if shell_call and (match := EXIT_CODE_RE.search(content)) and match.group(1) != "0":
                add_error(session, content, at)
        else:
            shell_call = False
    return session.started, session.entries


def group_turns(entries: list[dict]) -> list[list[dict]]:
    """Group cleaned session entries into turns starting at each user message."""
    turns: list[list[dict]] = []
    for entry in entries:
        if entry["kind"] == USER or not turns:
            turns.append([])
        turns[-1].append(entry)
    return turns


def _turn_time(turn: list[dict]) -> float:
    for entry in turn:
        if parsed := state.parse_time(entry.get("at") or ""):
            return parsed.timestamp()
    return float("inf")


def read_antigravity(path: Path) -> Session:
    cid = antigravity.conversation_id(path)
    row = antigravity.summaries().get(cid)
    if row is None:  # without it the workspace is unknown, so wait rather than archive it under the wrong project
        if time.time() - path.stat().st_mtime < NOT_LISTED_HOURS * 3600:
            raise NotReady(cid)
        raise OSError(f"not in conversation_summaries.db {NOT_LISTED_HOURS} hours after its last step")
    sides = antigravity.side_transcripts(cid)
    if not sides:
        started, entries = _antigravity_entries(path)
        return Session(antigravity.workspace(row), started, entries)
    started: dt.datetime | None = None
    timed: list[tuple[float, list[dict]]] = []
    for idx, source in enumerate((path, *sides)):
        try:
            part_started, part_entries = _antigravity_entries(source)
        except OSError:
            if idx == 0:
                raise
            continue
        if part_started and (started is None or part_started < started):
            started = part_started
        timed.extend((_turn_time(turn), turn) for turn in group_turns(part_entries))
    timed.sort(key=lambda item: item[0])
    return Session(antigravity.workspace(row), started, [entry for _, turn in timed for entry in turn])


def is_root(transcript: Transcript) -> bool:
    """Whether a transcript is a session of its own rather than a sub-agent's (Claude keeps those elsewhere)."""
    if transcript.host == "dsh":
        return not dsh.is_subagent(transcript.path)
    if transcript.host == "antigravity":
        return antigravity.is_root(transcript.session_id)
    if transcript.host != "codex":
        return True
    return not codex_is_subagent(transcript.path)


def codex_meta(path: Path) -> dict:
    """The thread's own session_meta payload: the first one, as a fork repeats its origin's after it."""
    meta = next(state.jsonl_records(path), {})
    return as_object(meta.get("payload"))


def codex_is_subagent(path: Path) -> bool:
    """A Codex sub-agent, or a task another host handed to Codex (`thread_source` set by a delegating skill)."""
    payload = codex_meta(path)
    return bool(payload.get("parent_thread_id")) or payload.get("thread_source") == CODEX_DELEGATE_SOURCE


def codex_origin(path: Path) -> str:
    """The thread a user forked this Codex thread from, '' for one of its own; a fork starts with a copy of its origin."""
    payload = codex_meta(path)
    return "" if payload.get("parent_thread_id") else str(payload.get("forked_from_id") or "")


def lineage(transcript: Transcript) -> set[str]:
    """The sessions whose conversation the transcript holds: its own, and the one it was forked from."""
    keys = {transcript.key, transcript.archive_key}
    if transcript.host == "codex" and (origin := codex_origin(transcript.path)):
        keys.add(f"codex:{origin}")
    elif transcript.host == "dsh" and (origin := dsh.fork_origin(transcript.path)):
        keys.add(f"dsh:{origin}")
    return keys


def read_session(transcript: Transcript) -> Session:
    readers = {"claude": read_claude, "codex": read_codex, "dsh": read_dsh, "antigravity": read_antigravity}
    return readers[transcript.host](transcript.path)

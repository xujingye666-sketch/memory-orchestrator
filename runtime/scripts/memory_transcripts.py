"""Find the hosts' transcripts and read them into conversations, without injected context or host notices."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import time
from collections import Counter, deque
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
# A slash command the user typed: what they asked for is its arguments.
CLAUDE_SLASH_RE = re.compile(r"<command-name>(/[^<\s]+)</command-name>(?:.*?<command-args>(.*?)</command-args>)?", re.DOTALL)
CLAUDE_MESSAGE_MARKERS = ('"type":"user"', '"type":"assistant"')
CLAUDE_SESSION_RE = re.compile(state.SESSION_UUID_PATTERN)
PASTE_TAG_RE = re.compile(r"</?pasted_content[^>]*>")
# Antigravity can take hours to list a conversation in conversation_summaries.db.
NOT_LISTED_HOURS = 24


class NotReady(Exception):
    """A session its host has not finished writing down; the next run tries again, and nothing is wrong yet."""


USER = "用户"
ASSISTANT = "助手"
COMMAND = "命令"
ERROR = "报错"
SKILL = "技能"
FILE = "文件"  # a file the session wrote or edited with a tool (not what its commands changed)
CHILD = "子会话"  # the archive key of a session another host ran for this one
TALK = (USER, ASSISTANT)
# Roles of a session someone other than the user started, archived nested under the one that started it.
SUBAGENT = "subagent"
DELEGATE = "delegate"
SIDE = "side"  # a side thread the user opened off a conversation
CONVERSATION_ROLES = ("", SIDE)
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
# What a command opens with that says nothing of what it does: the shell it is wrapped in, the folder it moves to, the
# console encoding it sets.  Stripped one after another from its start.
SHELL_PREAMBLE_RE = re.compile(
    r"""^(?:(?P<shell>(?:pwsh|powershell)(?:\.exe)?(?:\s+-(?!Command\b|c\b)\w+(?:\s+(?!-)[\w.]+)?)*\s+-(?:Command|c)\s+(?:@'\s*\n|["']))"""
    r"""|(?:cd|Set-Location|Push-Location)(?:\s+(?:/d|-LiteralPath|-Path))?\s+(?:"[^"\n]*"|'[^'\n]*'|[^\s;&|]+)\s*(?:&&|;|\n)"""
    r"""|\[Console\]::(?:Output|Input)Encoding\s*=\s*[^;\n]+(?:;|\n)|\$OutputEncoding\s*=\s*[^;\n]+(?:;|\n)"""
    r"""|chcp(?:\.com)?\s+65001\s*(?:>\s*\S+\s*)?(?:&&|;|\n)"""
    r"""|\$env:PYTHONUTF8\s*=\s*[^;\n]+(?:;|\n)|export\s+PYTHONUTF8=\S+\s*(?:&&|;|\n))\s*""", re.IGNORECASE)
# The memory system's own commands: what a session read or wrote of memory is in the Vault, not part of its work.
MEMORY_SELF_RE = re.compile(r"\bmemoryctl(?:\.cmd|\.py)?\b", re.IGNORECASE)
# Antigravity puts its timing ahead of a command's output, sometimes twice, and a header between code and output.
ANTIGRAVITY_TIMING_RE = re.compile(r"^(?:Created|Completed) At: \S+\s*\n", re.MULTILINE)
ANTIGRAVITY_OUTPUT_RE = re.compile(r"^(Command exited with code -?\d+\.)\s*\n\s*Command output:\s*\n", re.MULTILINE)
ANTIGRAVITY_PREVIEW_RE = re.compile(r"^The tool's output was truncated.*?Here is a preview[^\n]*\n", re.DOTALL)
# What a user sends to steer the host rather than to say something.
CONTROL_MESSAGES = {"/compact", "/clear", "/exit", "/status", "/cost", "/context"}
# A delegating tool ends its output naming the session it ran the task in (codex-delegate, antigravity-delegate).
# It may be read back later from a file, line numbers ahead, or arrive in a background task's notice.
DELEGATED_RE = re.compile(r"^[ \t]*(?:\d+(?:\t|→))?(thread|conversation): "
                          rf"({state.SESSION_UUID_PATTERN})\s*$", re.MULTILINE)
DELEGATE_HOSTS = {"thread": "codex", "conversation": "antigravity"}
CODEX_ROLLOUT_RE = re.compile(rf"({state.SESSION_UUID_PATTERN})\.jsonl(?:\.zst)?$")


def tidy_command(command: str) -> str:
    """The part of a shell command that tells what it did, '' for one the archive leaves out."""
    command = command.replace("\r\n", "\n").strip()
    if MEMORY_SELF_RE.search(command):
        return ""
    closing = ""  # of the shell it was wrapped in
    while stripped := SHELL_PREAMBLE_RE.match(command):
        if shell := stripped.group("shell"):
            closing = "'@" if shell.rstrip().endswith("@'") else shell[-1]
        command = command[stripped.end():]
    return command.rstrip().removesuffix(closing).strip()[:COMMAND_CHARS]


def tidy_error(text: str) -> str:
    """The end of an error's text without host wrapping, '' for the memory system's own."""
    text = text.replace("\r\n", "\n").strip()
    if MEMORY_SELF_RE.search(text):
        return ""
    text = ANTIGRAVITY_OUTPUT_RE.sub(r"\1\n", ANTIGRAVITY_TIMING_RE.sub("", ANTIGRAVITY_PREVIEW_RE.sub("", text)))
    return text.strip()[-ERROR_CHARS:].strip()


def tidy_user(text: str) -> str:
    """What the user said, '' for a message that only steers the host."""
    text = text.strip()
    return "" if text in CONTROL_MESSAGES else text


def tidy(kind: str, text: str) -> str:
    """An entry's text as the archive keeps it, '' to leave the entry out; reading a transcript and upgrading an old
    archive go through it alike, so the two agree."""
    if kind == COMMAND:
        return tidy_command(text)
    if kind == ERROR:
        return tidy_error(text)
    if kind == USER:
        return tidy_user(text)
    return text.strip()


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
        return stat.st_mtime, stat.st_size


def find_transcripts() -> list[Transcript]:
    """The transcripts of the hosts setup wired to memory: an unticked host's sessions stay out of the archive."""
    wired = set(config.hosts())
    found = []
    if "claude" in wired:
        projects = config.claude_home() / "projects"
        found += [Transcript("claude", path.stem, path, claude_origin(path)) for path in projects.glob("*/*.jsonl")]
        found += [Transcript("claude", path.stem, path) for path in projects.glob("*/*/subagents/*.jsonl")]
    if "codex" in wired:
        codex = config.codex_home()
        rollouts: dict[str, Path] = {}
        for directory in (codex / "sessions", codex / "archived_sessions"):
            # Codex compresses a rollout it has finished with; the plain one wins while both are there.
            for path in sorted(directory.rglob("rollout-*.jsonl*"), key=lambda item: item.suffix == ".jsonl"):
                if match := CODEX_ROLLOUT_RE.search(path.name):
                    rollouts[match.group(1)] = path
        found += [Transcript("codex", session_id, path) for session_id, path in rollouts.items()]
    if "dsh" in wired:
        found.extend(Transcript("dsh", path.parent.name, path) for path in dsh.logs())
    if "antigravity" in wired:
        found.extend(Transcript("antigravity", antigravity.conversation_id(path), path) for path in antigravity.transcripts())
    return found


@dataclass
class Session:
    """A host session as the archive keeps it, filled in while its transcript is read."""
    cwd: str
    started: dt.datetime | None
    # {kind, text, at} in order: what was said, run and failed, which skills it used and which files it changed, and
    # (CHILD) a session another host ran for it; no notices.
    entries: list[dict] = field(default_factory=list)
    # The session that started this one when the user did not: its archive key, and SUBAGENT, DELEGATE or SIDE.
    parent: str = ""
    role: str = ""
    models: Counter[str] = field(default_factory=Counter)  # model calls
    tools: Counter[str] = field(default_factory=Counter)  # tool calls; an MCP tool as mcp__<server>__<tool>
    tokens: Counter[str] = field(default_factory=Counter)  # input (not from cache), cached and output

    def add(self, kind: str, text: str, at: dt.datetime | None) -> None:
        """Keep an entry as `tidy` leaves it; a skill or file already named in this turn is not named again."""
        text = tidy(kind, text)
        if not text:
            return
        if kind in (SKILL, FILE, CHILD):
            for entry in reversed(self.entries):
                if entry["kind"] == kind and entry["text"] == text:
                    return
                if entry["kind"] == USER:
                    break
        self.entries.append({"kind": kind, "text": text, "at": at.isoformat() if at else ""})

    def call(self, tool: str) -> None:
        if tool:
            self.tools[tool] += 1

    def spend(self, model: str, *, fresh: int = 0, cached: int = 0, output: int = 0) -> None:
        """One model call: which model, and the tokens it read (fresh and from cache) and wrote."""
        if model:
            self.models[model] += 1
        for name, tokens in (("input", fresh), ("cached", cached), ("output", output)):
            if tokens > 0:
                self.tokens[name] += tokens

    def delegated(self, output: str, at: dt.datetime | None) -> None:
        """Note the sessions a delegating tool says, in this output, it ran a task in."""
        for word, session_id in DELEGATED_RE.findall(output):
            self.add(CHILD, f"{DELEGATE_HOSTS[word]}:{session_id}", at)

    @property
    def usage(self) -> dict[str, dict[str, int]]:
        found = {name: {key: value for key, value in counter.items() if value}
                 for name, counter in (("models", self.models), ("tools", self.tools), ("tokens", self.tokens))}
        return {name: values for name, values in found.items() if values}


def as_object(value: object) -> dict:
    """A JSON object from a host's record, {} when the field is missing or has another shape."""
    return value if isinstance(value, dict) else {}


def block_texts(content, kinds: tuple[str, ...]) -> list[str]:
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [str(block.get("text") or "") for block in content if isinstance(block, dict) and block.get("type") in kinds]


def text_blocks(content, kinds: tuple[str, ...]) -> str:
    return "\n".join(block_texts(content, kinds))


def claude_origin(path: Path) -> str:
    """The session a Claude Code transcript was forked from, '' for one of its own.

    A fork starts as a copy of its origin's lines, which keep the origin's sessionId."""
    with contextlib.suppress(OSError):
        for record in state.jsonl_records(path, CLAUDE_MESSAGE_MARKERS):
            if record.get("type") in ("user", "assistant") and (first := str(record.get("sessionId") or "")):
                # The id names an archive file, so only an id shaped like Claude Code's own is taken.
                return first if first != path.stem and CLAUDE_SESSION_RE.fullmatch(first) else ""
    return ""


CLAUDE_FILE_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
# Claude Code loads a skill, whether the model called the Skill tool or the user typed its slash command, as a hidden
# message opening with the skill's folder.
CLAUDE_SKILL_PREFIX = "Base directory for this skill:"
CLAUDE_ASK_TOOL = "AskUserQuestion"
CLAUDE_ANSWERS_RE = re.compile(r"^(?:Your questions have been answered|User has answered your questions):\s*|\s*You can now continue[^\n]*$")
NO_MODEL = "<synthetic>"  # a reply Claude Code wrote itself


def count(source: dict, *names: str) -> int:
    """The sum of a usage record's token fields, a missing or odd one counting 0."""
    return sum(value for name in names if isinstance(value := source.get(name), int) and not isinstance(value, bool))


def spend_claude(session: Session, model: str, usage: dict) -> None:
    session.spend(model, fresh=count(usage, "input_tokens", "cache_creation_input_tokens"),
                  cached=count(usage, "cache_read_input_tokens"), output=count(usage, "output_tokens"))


def read_claude(path: Path) -> Session:
    session = Session("", None)
    # A sub-agent's transcript is all sidechain; in a session's own, sidechain lines are a sub-agent's copied in.
    subagent = path.parent.name == "subagents"
    tools: dict[str, str] = {}  # tool_use id -> tool name
    counted: set[str] = set()  # one API message spans several lines, each repeating its usage
    for record in state.jsonl_records(path, CLAUDE_MESSAGE_MARKERS):
        session.cwd = session.cwd or str(record.get("cwd") or "")
        session.started = session.started or state.record_time(record)
        if (record.get("isSidechain") and not subagent) or record.get("type") not in ("user", "assistant"):
            continue
        at = state.record_time(record)
        message = as_object(record.get("message"))
        content = message.get("content")
        text = text_blocks(content, ("text",))
        if record.get("isMeta"):
            if text.startswith(CLAUDE_SKILL_PREFIX):
                session.add(SKILL, Path(text.removeprefix(CLAUDE_SKILL_PREFIX).strip().splitlines()[0].strip()).name, at)
            continue
        if record["type"] == "user":
            slash = CLAUDE_SLASH_RE.search(text)
            text = PASTE_TAG_RE.sub("", CLAUDE_TAG_RE.sub("", text)).strip()
            if slash and (arguments := (slash.group(2) or "").strip()):  # a bare /compact or /doctor says nothing
                text = f"{slash.group(1)} {arguments}\n{text}".strip()
            if text.startswith(CLAUDE_NOTICE_PREFIXES):
                session.delegated(text, at)
            elif not record.get("isCompactSummary"):
                session.add(USER, text, at)
        else:
            session.add(ASSISTANT, text, at)
            message_id = str(message.get("id") or "")
            if message.get("model") != NO_MODEL and message_id not in counted:
                counted.add(message_id)
                usage = as_object(message.get("usage"))
                spend_claude(session, str(message.get("model") or ""), usage)
                for step in usage.get("iterations") or ():  # the advisor's calls are not in the message's own usage
                    if isinstance(step, dict) and step.get("type") == "advisor_message":
                        spend_claude(session, str(step.get("model") or ""), step)
        for block in content if isinstance(content, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                name, arguments = str(block.get("name") or ""), as_object(block.get("input"))
                tools[str(block.get("id") or "")] = name
                session.call(name)
                if name in SHELL_TOOLS:
                    session.add(COMMAND, str(arguments.get("command") or ""), at)
                elif name in CLAUDE_FILE_TOOLS:
                    session.add(FILE, str(arguments.get(CLAUDE_FILE_TOOLS[name]) or ""), at)
            elif block.get("type") == "tool_result":
                name = tools.get(str(block.get("tool_use_id") or ""), "")
                result = text_blocks(block.get("content"), ("text",))
                if block.get("is_error"):
                    session.add(ERROR, f"{name}: {result}" if name and name not in SHELL_TOOLS else result, at)
                elif name == CLAUDE_ASK_TOOL:  # what the user chose in the question dialog is their reply
                    session.add(USER, CLAUDE_ANSWERS_RE.sub("", result), at)
                else:
                    session.delegated(result, at)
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


CODEX_OUTPUT_BLOCKS = ("input_text", "output_text", "text")


def codex_error(output) -> str:
    """Error text of a Codex shell tool output, '' when it succeeded."""
    blocks = block_texts(output, CODEX_OUTPUT_BLOCKS)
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


CODEX_RECORDS = ('"session_meta"', '"response_item"', '"item_completed"', '"token_count"', '"token_usage_record"', '"turn_context"')
# Codex runs a model's tool calls as a JavaScript cell; what the cell did is reported item by item.
CODEX_CELL = "exec"
CODEX_SIDE_BOUNDARY = "Side conversation boundary."
# A message with attachments: a list of files and app snapshots, then what the user asked.
CODEX_REQUEST_RE = re.compile(r"^## My request:[ \t]*\n?", re.MULTILINE)
CODEX_ATTACHED_FILE_RE = re.compile(r"^## (.+?): ", re.MULTILINE)
CODEX_IMAGE_RE = re.compile(r"<image name=[^>]*>\s*</image>")
CODEX_ANSWERS_RE = re.compile(r"<send_user_message_question_reply>\s*(.*?)\s*</send_user_message_question_reply>", re.DOTALL)
SKILL_PATH_RE = re.compile(r"[\\/]skills[\\/]([^\\/'\"\s()\[\]]+)[\\/]SKILL\.md", re.IGNORECASE)


def codex_user_text(text: str) -> str:
    """What the user said in a Codex message: without the attachments' contents, and answers as question and answer."""
    if answers := CODEX_ANSWERS_RE.search(text):
        try:
            items = [as_object(item) for item in json.loads(answers.group(1))]
        except ValueError:
            items = []
        return "\n".join(f"问：{item.get('question', '')}\n答：{item.get('answer', '')}" for item in items)
    if request := CODEX_REQUEST_RE.search(text):
        files = CODEX_ATTACHED_FILE_RE.findall(text[:request.start()])
        text = (f"（附件：{'、'.join(files)}）\n" if files else "") + text[request.end():]
    return CODEX_IMAGE_RE.sub("", text).strip()


def codex_command(item: dict) -> str:
    """The script of a command item: its argv is the shell, its flag and the script."""
    command = item.get("command")
    if not isinstance(command, list):
        return str(command or "")
    argv = [str(part) for part in command if part is not None]
    return argv[-1] if len(argv) >= 3 and argv[-2].lower() in ("-command", "-c", "/c") else " ".join(argv)


def codex_item(session: Session, item: dict, at: dt.datetime | None) -> bool:
    """Record what a completed item did; whether it was one of the kinds a cell's work is told by."""
    kind, failed = item.get("type"), item.get("status") == "failed"
    if kind == "CommandExecution":
        command, output = codex_command(item), str(item.get("aggregated_output") or "")
        session.call("exec_command")
        session.add(COMMAND, command, at)
        for skill in SKILL_PATH_RE.findall(command):
            session.add(SKILL, skill, at)
        code = item.get("exit_code")
        if failed or (isinstance(code, int) and code != 0):
            session.add(ERROR, output or f"exit code {code}", at)
        session.delegated(output, at)
    elif kind == "FileChange":
        session.call("apply_patch")
        for target, change in as_object(item.get("changes")).items():
            session.add(FILE, str(as_object(change).get("move_path") or target), at)
        if failed:
            session.add(ERROR, f"apply_patch: {item.get('stderr') or item.get('stdout') or ''}", at)
    elif kind == "McpToolCall":
        name = f"mcp__{item.get('server')}__{item.get('tool')}"
        session.call(name)
        result = as_object(item.get("result"))
        if failed or result.get("isError"):
            session.add(ERROR, f"{name}: {text_blocks(result.get('content'), ('text',)) or item.get('error') or ''}", at)
    else:
        return False
    return True


def read_codex(path: Path) -> Session:
    session = Session("", None)
    shell_calls: set[str] = set()
    # Entries read from tool calls and their outputs; a rollout whose items tell the same work drops them.
    fallback_positions: set[int] = set()
    itemized = False
    history_end = 0  # a sub-agent's rollout opens with a copy of its parent's records, before this ordinal
    total: dict = {}
    turn_models: Counter[str] = Counter()  # each turn's model, for a rollout that records no usage per call
    for record in state.jsonl_records(path, CODEX_RECORDS):
        payload = as_object(record.get("payload"))
        at = state.record_time(record)
        kind = payload.get("type")
        if record.get("type") == "session_meta":
            if not session.cwd:  # a resumed or forked rollout repeats session_meta; the first one describes this thread
                session.cwd = str(payload.get("cwd") or "")
                session.started = state.record_time(payload, record)
                history_end = payload.get("subagent_history_start_ordinal") or 0
            continue
        if isinstance(record.get("ordinal"), int) and isinstance(history_end, int) and record["ordinal"] < history_end:
            continue
        if record.get("type") == "token_usage_record":
            session.spend(str(payload.get("model") or ""))
        elif record.get("type") == "turn_context" and (model := str(payload.get("model") or "")):
            turn_models[model] += 1
        elif kind == "token_count":
            total = as_object(as_object(payload.get("info")).get("total_token_usage")) or total
        elif kind == "item_completed":
            itemized = codex_item(session, as_object(payload.get("item")), at) or itemized
        elif record.get("type") != "response_item":
            continue
        elif kind == "message" and payload.get("role") in ("user", "assistant"):
            text = text_blocks(payload.get("content"), ("input_text", "output_text")).strip()
            if payload["role"] == "assistant":
                session.add(ASSISTANT, text, at)
            elif text.startswith(CODEX_SIDE_BOUNDARY):
                # A side conversation starts as a copy of its thread; what follows the boundary is its own.
                session.entries.clear()
                fallback_positions.clear()
                turn_models.clear()
                session.role = SIDE
            elif not text.startswith(CODEX_INJECTED_PREFIXES):
                text = codex_user_text(text)
                session.add(USER, text, at)
                for skill in re.findall(r"\[\$([^\]]+)\]\(", text):  # a skill the user named as $name
                    session.add(SKILL, skill, at)
        elif kind in ("custom_tool_call", "function_call"):
            name = str(payload.get("name") or "")
            if name != CODEX_CELL:
                session.call(name)
            if name in SHELL_TOOLS:
                if call_id := str(payload.get("call_id") or ""):
                    shell_calls.add(call_id)
                before = len(session.entries)
                session.add(COMMAND, str(payload.get("input") or "") if kind == "custom_tool_call" else tool_command(payload.get("arguments")), at)
                fallback_positions.update(range(before, len(session.entries)))
        elif kind in ("custom_tool_call_output", "function_call_output") and str(payload.get("call_id") or "") in shell_calls:
            output = payload.get("output")
            # An item telling the same delegation adds nothing more: a turn holds each nested session once.
            session.delegated("\n".join(block_texts(output, CODEX_OUTPUT_BLOCKS)), at)
            if error := codex_error(output):
                before = len(session.entries)
                session.add(ERROR, error, at)
                if not error.startswith("Script failed"):  # a cell's own failure is no item's
                    fallback_positions.update(range(before, len(session.entries)))
    if itemized:
        session.entries = [entry for position, entry in enumerate(session.entries) if position not in fallback_positions]
    if not session.models:
        session.models.update(turn_models)
    if total:
        cached = count(total, "cached_input_tokens")
        session.tokens.update(input=max(count(total, "input_tokens") - cached, 0), cached=cached, output=count(total, "output_tokens"))
    return session


def arguments_of(arguments) -> dict:
    """A tool call's arguments, given as an object or as JSON text; {} when they are something else."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return {}
    return as_object(arguments)


def tool_command(arguments) -> str:
    """The command in a tool call's arguments, or the arguments as they are."""
    parsed = arguments_of(arguments)
    return str(parsed.get("command") or parsed.get("cmd") or "") if parsed else str(arguments or "")


DSH_EXIT_RE = re.compile(r"exit code: (-?\d+)")
DSH_FILE_TOOLS = ("edit", "write")


def read_dsh(path: Path) -> Session:
    session = Session("", None)
    names: dict[str, str] = {}  # tool call id -> tool name
    outputs: dict[str, str] = {}  # shell call id -> its result text
    for record in dsh.events(path):
        data = as_object(record.get("data"))
        at = state.epoch_ms(record.get("time"))
        kind = record.get("type")
        if kind == "session":  # the header
            session.cwd = str(record.get("cwd") or "")
            session.started = state.epoch_ms(record.get("createdAt"))
        elif kind == "user/message" and as_object(data.get("source")).get("kind") == "user":
            # Other user/message kinds are context DSH or a hook injected.
            session.add(USER, text_blocks(data.get("content"), ("text",)), at)
        elif kind == "compaction/summary" or (kind == "assistant/message" and isinstance(data.get("message"), dict)):
            model = ""
            if kind == "assistant/message":
                message = data["message"]
                session.add(ASSISTANT, text_blocks(message.get("content"), ("text",)), at)
                model = str(as_object(message.get("source")).get("model") or "")
            usage = as_object(data.get("usage"))
            session.spend(model, fresh=count(usage, "inputTokens", "cacheWriteTokens"),
                          cached=count(usage, "cacheReadTokens"), output=count(usage, "outputTokens"))
        elif kind == "tool/call":
            name, arguments = str(data.get("name") or ""), arguments_of(data.get("arguments"))
            names[str(data.get("callId") or "")] = name
            session.call(name)
            if name in SHELL_TOOLS:
                session.add(COMMAND, str(arguments.get("command") or ""), at)
            elif name == "skill":
                session.add(SKILL, str(arguments.get("name") or ""), at)
            elif name in DSH_FILE_TOOLS:
                session.add(FILE, str(arguments.get("file_path") or ""), at)
        elif kind == "tool/result":
            message = as_object(data.get("message"))
            call_id, text = str(message.get("toolCallId") or ""), text_blocks(message.get("content"), ("text",))
            name = names.get(call_id, "")
            session.delegated(text, at)
            if name in SHELL_TOOLS:  # whether it failed is told when its job settles
                outputs[call_id] = text
            elif message.get("isError"):
                session.add(ERROR, f"{name}: {text}", at)
        elif kind == "job/settled":
            # A shell result reads as a success whatever the exit code; the settled job tells.
            call_id = str(as_object(data.get("toolCall")).get("callId") or "")
            detail = str(data.get("detail") or "")
            code = DSH_EXIT_RE.search(detail)
            if data.get("status") == "killed" or (code and code.group(1) != "0"):
                session.add(ERROR, outputs.get(call_id) or detail, at)
        elif kind == "tool/ptc-dispatch" and data.get("name") in SHELL_TOOLS:
            # What code-mode calls ran; the outer tool/call holds only the script around them.
            session.add(COMMAND, tool_command(data.get("arguments")), at)
            if data.get("isError"):
                session.add(ERROR, text_blocks(data.get("content"), ("text",)), at)
    return session


ANTIGRAVITY_FILE_TOOLS = ("edit_file", "write_file", "replace_file_content", "write_to_file")
SKILL_FILE_RE = re.compile(r"[\\/]skills[\\/]([^\\/]+)[\\/]SKILL\.md$", re.IGNORECASE)


def antigravity_tool(call: dict) -> str:
    args = as_object(call.get("args"))
    name = str(call.get("name") or "")
    return f"mcp__{args.get('ServerName')}__{args.get('ToolName')}" if name == "call_mcp_tool" else name


# What one conversation sends another (a parent its sub-agent, and back), delivered as a system message.
AGENT_MESSAGE_RE = re.compile(r"\[Message\] timestamp=\S+ sender=(\S+) priority=\S+ content=(.*?)(?:\n</SYSTEM_MESSAGE>|\Z)", re.DOTALL)


def read_antigravity_steps(path: Path, parent: str = "") -> Session:
    """One transcript's steps; each GENERIC step is the result of the next tool call its model step made.  A
    sub-agent is asked by its parent's messages, which count as what its user said."""
    session = Session("", None)
    pending: deque[str] = deque()
    for record in state.jsonl_records(path):
        at = state.parse_time(str(record.get("created_at") or ""))
        session.started = session.started or at
        content = str(record.get("content") or "")
        kind = record.get("type")
        if kind == "USER_INPUT" and record.get("source") == "USER_EXPLICIT":
            # Other SYSTEM_MESSAGE steps are what Antigravity or a hook injected.
            session.add(USER, antigravity.user_text(content), at)
        elif kind == "SYSTEM_MESSAGE" and parent and (sent := AGENT_MESSAGE_RE.search(content)) and sent.group(1) == parent:
            session.add(USER, sent.group(2), at)
        elif kind in ("PLANNER_RESPONSE", "CHECKPOINT"):
            # A checkpoint is the model call that compacted the conversation.
            session.spend(str(record.get("model") or ""), fresh=count(record, "input_tokens"),
                          cached=count(record, "cache_read_tokens"), output=count(record, "output_tokens"))
            if kind == "CHECKPOINT":
                continue
            session.add(ASSISTANT, content, at)
            pending.clear()
            for call in record.get("tool_calls") or ():
                if not isinstance(call, dict):
                    continue
                args, name = as_object(call.get("args")), antigravity_tool(call)
                pending.append(name)
                session.call(name)
                if name == ANTIGRAVITY_SHELL:
                    session.add(COMMAND, str(args.get("CommandLine") or ""), at)
                elif name in ANTIGRAVITY_FILE_TOOLS:
                    session.add(FILE, str(args.get("Path") or args.get("TargetFile") or ""), at)
                elif skill := SKILL_FILE_RE.search(str(args.get("Path") or args.get("AbsolutePath") or "")):
                    session.add(SKILL, skill.group(1), at)
        elif kind == "GENERIC" and pending:
            name = pending.popleft()
            code = EXIT_CODE_RE.search(content)
            if record.get("error"):
                session.add(ERROR, f"{name}: {record['error']}", at)
            elif name in (ANTIGRAVITY_SHELL, "manage_task") and code and code.group(1) != "0":
                session.add(ERROR, content, at)
            session.delegated(content, at)
    return session


def group_turns(entries: list[dict]) -> list[list[dict]]:
    """Group cleaned session entries into turns starting at each user message."""
    turns: list[list[dict]] = []
    for entry in entries:
        if entry["kind"] == USER or not turns:
            turns.append([])
        turns[-1].append(entry)
    return turns


def read_antigravity(path: Path) -> Session:
    cid = antigravity.conversation_id(path)
    # A side thread is not listed itself: it works in its root conversation's workspace.
    row = antigravity.summaries().get(antigravity.root_conversation(cid) or cid)
    if row is None:  # without it the workspace is unknown, so wait rather than archive it under the wrong project
        if time.time() - path.stat().st_mtime < NOT_LISTED_HOURS * 3600:
            raise NotReady(cid)
        raise OSError(f"not in conversation_summaries.db {NOT_LISTED_HOURS} hours after its last step")
    session = read_antigravity_steps(path, "" if row.get("conversation_id") != cid else str(row.get("parent_conversation_id") or ""))
    session.cwd = antigravity.workspace(row)
    return session


def codex_meta(path: Path) -> dict:
    """The thread's own session_meta payload: the first one, as a fork repeats its origin's after it."""
    meta = next(state.jsonl_records(path), {})
    return as_object(meta.get("payload"))


def codex_relation(path: Path) -> tuple[str, str]:
    payload = codex_meta(path)
    if parent := str(payload.get("parent_thread_id") or ""):
        return f"codex:{parent}", SUBAGENT
    return ("", DELEGATE) if payload.get("thread_source") == CODEX_DELEGATE_SOURCE else ("", "")


def codex_is_subagent(path: Path) -> bool:
    """A Codex sub-agent, or a task another host handed to Codex (`thread_source` set by a delegating skill)."""
    return bool(codex_relation(path)[1])


def codex_origin(path: Path) -> str:
    """The thread a user forked this Codex thread from, '' for one of its own; a fork starts with a copy of its origin."""
    payload = codex_meta(path)
    return "" if payload.get("parent_thread_id") else str(payload.get("forked_from_id") or "")


def claude_parent(path: Path) -> str:
    """The session or sub-agent that started a Claude Code sub-agent: a nested one names its parent agent."""
    with contextlib.suppress(OSError, ValueError):
        meta = json.loads(path.with_name(f"{path.stem}.meta.json").read_text(encoding="utf-8"))
        if isinstance(meta, dict) and (agent := str(meta.get("parentAgentId") or "")):
            return f"claude:agent-{agent}"
    return f"claude:{path.parents[1].name}"


def relation(transcript: Transcript) -> tuple[str, str]:
    """(parent, role) of a session someone other than the user started, ('', '') for the user's own.

    The parent is the archive key of the session that started it, '' when the session cannot tell (a delegated task:
    the delegating session's output names it, see Session.delegated)."""
    path = transcript.path
    if transcript.host == "claude":
        return (claude_parent(path), SUBAGENT) if path.parent.name == "subagents" else ("", "")
    if transcript.host == "codex":
        return codex_relation(path)
    if transcript.host == "dsh":
        head = dsh.header(path)
        if head.get("delegationDepth") or head.get("origin") == "subagent":
            return (f"dsh:{parent}" if (parent := str(head.get("parentSession") or "")) else ""), SUBAGENT
        return "", ""
    conversation = transcript.session_id
    if side_of := antigravity.parents().get(conversation, ""):
        return f"antigravity:{side_of}", SIDE
    row = antigravity.summaries().get(conversation) or {}
    if parent := str(row.get("parent_conversation_id") or ""):
        return f"antigravity:{parent}", SUBAGENT
    if not row and antigravity.is_subagent(conversation):  # one not yet listed
        return "", SUBAGENT
    # The CLI runs what another host hands over; that host's output names it.
    return ("", DELEGATE) if antigravity.from_cli(path) else ("", "")


def lineage(transcript: Transcript) -> set[str]:
    """The sessions whose conversation the transcript holds or continues: its own, the one it was forked from, and
    those that started it; one of them incognito keeps it out of memory."""
    keys = {transcript.key, transcript.archive_key}
    if transcript.host == "codex" and (origin := codex_origin(transcript.path)):
        keys.add(f"codex:{origin}")
    elif transcript.host == "dsh" and (origin := dsh.fork_origin(transcript.path)):
        keys.add(f"dsh:{origin}")
    elif transcript.host == "antigravity" and (root := antigravity.root_conversation(transcript.session_id)):
        keys.add(f"antigravity:{root}")
    if parent := relation(transcript)[0]:
        keys.add(parent)
        if transcript.host == "claude" and parent.startswith("claude:agent-"):  # a nested agent's session
            keys.add(f"claude:{transcript.path.parents[1].name}")
    return keys


READERS = {"claude": read_claude, "codex": read_codex, "dsh": read_dsh, "antigravity": read_antigravity}


def read_session(transcript: Transcript) -> Session:
    session = READERS[transcript.host](transcript.path)
    parent, role = relation(transcript)
    if session.role == SIDE and not role:  # a Codex side conversation tells itself apart only by its boundary
        parent, role = f"codex:{codex_origin(transcript.path)}", SIDE
    session.parent, session.role = parent, role
    return session

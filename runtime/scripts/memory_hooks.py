#!/usr/bin/env python3
"""Host hooks of Claude Code, Codex, DeepSeek Harness (DSH) and Antigravity.

    session-start   re-inject the brief of a session already opened (resumed or compacted)
    prompt-submit   open a session on its first message: number it within its project and
                    inject the brief (the project's 现状 with repo drift and stale items, the
                    待办 due now, those long overdue and any alert of the memory system), or
                    make it incognito when that message is the incognito word alone; then
                    inject 话题 待办 the message mentions or means, point at related sessions
    stop            once the context grew past the threshold since the opening
                    context or the last write or nudge, ask for one 现状 write

The brief waits for the first message because SessionStart cannot see it.  An incognito session,
and a fork of one, gets nothing but a note that it runs without memory.

Antigravity runs session-start on SessionStart, prompt-submit on PreInvocation and stop on Stop,
and takes and gives its own JSON shapes.  A hook never fails its host: any error ends as exit 0
plus a line in logs/hooks.jsonl, or on stderr alone when the config that places the logs cannot be read.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# The embeddable Python leaves a script's own directory off the path; the Runtime's modules import each other.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import memory_antigravity as antigravity
import memory_config as config
import memory_dsh as dsh
import memory_index as index
import memory_local as local
import memory_models as models
import memory_state as state
import memory_transcripts as sources
import memory_vault as vault

NUDGE_MARK = "记忆补写："
NUDGE = NUDGE_MARK + (
    "本会话自上次写记忆以来上下文已增长超过 {tokens} token，还没更新现状。"
    "按 agent-memory-vault Skill 把现状（确有待办时连同待办）改写成现在的样子并 save，然后只回一句写了哪些文件；"
    "现状确实没有变化就只回复「现状无需更新」。不要重复之前的汇报。"
)
# How a session handles the 待办 and stale 现状 items it is shown; the Skill gives the full rule.
TODO_GUIDE = "和本次任务同一处、小而可回退、不用用户拿主意的顺手做掉并删除；其余在汇报末尾逐条问用户要不要做"
OVERDUE_GUIDE = f"放了超过 {vault.TODO_ASK_DAYS} 天，在汇报末尾逐条问用户：还要留着就把行尾「记于」改成今天并 save，不要了就删掉"
STALE_DOING_GUIDE = f"满 {vault.STATE_DOING_DAYS} 天未更新：先对照现场或仓库核实，已做完就删掉，仍在进行就把行尾「核于」改成今天并 save；只有现场查不出的才在汇报末尾问用户"
STALE_FACT_GUIDE = (
    f"满 {vault.STATE_FACT_DAYS} 天未核对，不当权威：仅在和本次任务相关时，动手前自己查本机或现场核实（看阻碍是否还在或有更好途径），"
    "能查明的严禁问用户，只有机器查不出来的才问；核实有效就把行尾「核于」改成今天并 save，不成立就改掉或删掉；"
    "与本次无关的直接忽略，不要验证也不要在汇报里提"
)
# Prompts that carry no topic of the user's: Claude Code sends a finished background task and
# the mark of an interruption back as a prompt, and DSH a blocking Stop reason (the nudge).
HOST_NOTICE_PREFIXES = ("<task-notification>", sources.INTERRUPTED, NUDGE_MARK)
HUB_POINTERS = 5
PROJECT_MARKERS = frozenset(name.casefold() for name in (
    ".git", "AGENTS.md", "CLAUDE.md", "package.json", "pyproject.toml", "Cargo.toml",
    "go.mod", "pom.xml", "build.gradle", "build.gradle.kts", "CMakeLists.txt",
    "Makefile", "pubspec.yaml", "composer.json", "Gemfile",
))
PROJECT_SUFFIXES = (".sln", ".csproj")
COMMON_TOP_DIRS = ("Desktop", "桌面", "Documents", "文档", "Downloads", "下载")


def emit_context(actor: str, event: str, text: str) -> None:
    if actor == "antigravity":
        output: dict[str, Any] = {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
    else:
        output = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    print(json.dumps(output, ensure_ascii=False))


def emit_rejection(actor: str, message: str) -> None:
    """Keep a submitted message from the model and show the user why."""
    if actor != "antigravity":
        emit_block(actor, message)
        return
    output = {"injectSteps": [{"errorMessage": {"userMessage": message}}], "terminationBehavior": "terminate"}
    print(json.dumps(output, ensure_ascii=False))


def emit_block(actor: str, reason: str) -> None:
    # Antigravity's Stop goes on with "continue" and gives the reason to the model as a system message.
    print(json.dumps({"decision": "continue" if actor == "antigravity" else "block", "reason": reason}, ensure_ascii=False))


def host_payload(actor: str, event: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """The host's payload in the keys the handlers read (Claude Code's), with what the host leaves out;
    None for a call that brings nothing to answer or log."""
    if actor == "antigravity":
        payload = antigravity.hook_payload(payload)
        # PreInvocation runs before every model call of a turn; only the first one carries a new message.
        return payload if event != "prompt-submit" or "prompt" in payload else None
    if actor == "dsh":
        # DSH gives no transcript path: the log is found by session id, '' until session persistence wrote it.
        payload["transcript_path"] = str(dsh.log_path(str(payload.get("session_id") or "")) or "")
    elif (actor in ("claude", "codex") and event == "prompt-submit"
          and (log := state.transcript_path(str(payload.get("transcript_path") or "")))
          and (origin := (sources.claude_origin if actor == "claude" else sources.codex_origin)(log))):
        payload["root_session_id"] = origin  # a fork's origin is the same conversation, no pointer to it
    return payload


def is_subagent(actor: str, payload: dict[str, Any]) -> bool:
    """Whether the session works for another session rather than the user; it gets no memory of its own."""
    if os.environ.get("AGENT_MEMORY_SUBAGENT") == "1":
        return True
    if actor == "dsh":
        # The bridge carries depth even before the log exists.
        if payload.get("delegation_depth"):
            return True
        log = payload.get("transcript_path")
        return bool(log and dsh.is_subagent(Path(log)))
    if actor == "antigravity":
        return antigravity.is_subagent(payload["session_id"])
    return (actor == "codex"
            and (path := state.transcript_path(str(payload.get("transcript_path") or ""))) is not None
            and sources.codex_is_subagent(path))


def session_of(payload: dict[str, Any], actor: str) -> str:
    return state.session_key(actor, next((str(payload[key]) for key in ("session_id", "thread_id") if payload.get(key)), ""))


def cwd_of(payload: dict[str, Any]) -> str:
    return str(payload.get("cwd") or "").strip() or os.getcwd()


# ---- session-start ---------------------------------------------------------------


SYNC_SILENCE_HOURS = 2
FIRST_SENTENCE_RE = re.compile(r"^(\s*- .*?[。；;]).+$")


def alerts(conn) -> list[str]:
    """What the scheduled run found wrong, plus that run no longer happening."""
    found = json.loads(state.get_setting(conn, "alerts") or "[]")
    last_run = json.loads(state.get_setting(conn, "sync:last_run") or "null")
    if last_run:
        # Counted in time awake, so the night a sleeping machine missed the task is no alert.
        awake = state.awake_seconds()
        if (awake - last_run["awake"] if awake >= last_run["awake"] else awake) > SYNC_SILENCE_HOURS * 3600:
            found.append(f"后台存档自 {state.local_time(last_run['at'])} 起没有运行，检查计划任务 AgentMemorySync")
    return found


def memoryctl_command(actor: str) -> str:
    """A copyable command for PowerShell, Bash and cmd; the installer checks the path needs no quoting."""
    return f"{config.memoryctl().as_posix()} --actor {actor}"


def first_sentences(text: str) -> str:
    """Each item of a 现状 cut to its first sentence (without its trailing verification date); headings and other lines stay."""
    return "\n".join(FIRST_SENTENCE_RE.sub(r"\1…", vault.strip_state_stamp(line)) for line in text.splitlines())


def state_repo_drift(project: vault.Project) -> str:
    """Whether the project's repositories moved on since its 现状 content was last committed."""
    if not project.directories:
        return ""
    written = vault.state_content_committed_at(project.rel(vault.STATE))
    if written is None:
        return ""
    day = dt.datetime.fromtimestamp(written).date()
    commits = sum(vault.commits_since(directory, written) for directory in project.directories)
    return f"；写于 {day:%m-%d}，之后项目仓库有 {commits} 次提交，先和现场对照" if commits else ""


def _git_root(path: Path) -> Path | None:
    for current in (path, *path.parents):
        try:
            if (current / ".git").exists():
                return current
        except OSError:
            return None
    return None


def _has_project_marker(path: Path) -> bool:
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                folded = entry.name.casefold()
                if folded in PROJECT_MARKERS or folded.endswith(PROJECT_SUFFIXES):
                    return True
    except OSError:
        return False
    return False


def _directory_variants(path_text: str) -> set[str]:
    """Both the path as written and its resolved form, so Windows 8.3 short names match their long names."""
    norm = vault.normalize_directory(path_text)
    variants = {norm} if norm else set()
    try:
        resolved = vault.normalize_directory(str(Path(path_text).resolve()))
        if resolved:
            variants.add(resolved)
    except OSError:
        pass
    return variants


def candidate_project_directory(cwd: str, projects: list[vault.Project]) -> str | None:
    """The project root to ask about once when an unassigned session opens in an unregistered project directory."""
    cleaned = vault.clean_directory(cwd)
    if not cleaned:
        return None
    try:
        path = Path(os.path.abspath(cleaned))
        if not path.is_dir():
            return None
    except OSError:
        return None
    candidate = _git_root(path) or (path if _has_project_marker(path) else None)
    if candidate is None or candidate.parent == candidate:
        return None
    candidate_text = vault.clean_directory(str(candidate))
    candidate_norms = _directory_variants(candidate_text)
    blocked_roots: set[str] = set()
    for base in (Path.home(), Path.home().resolve()):
        blocked_roots.update(_directory_variants(str(base)))
        for name in COMMON_TOP_DIRS:
            blocked_roots.update(_directory_variants(str(base / name)))
    if candidate_norms & blocked_roots or any(vault.excluded(item) for item in candidate_norms):
        return None
    project_norms = {variant for row in projects for item in row.directories for variant in _directory_variants(item)}
    if any(vault.contains(existing, target) or vault.contains(target, existing)
           for existing in project_norms for target in candidate_norms):
        return None
    return candidate_text


def brief(project: vault.Project, number: int, today: dt.date, actor: str, warnings: list[str],
          project_prompt: str = "") -> str:
    state_path = project.rel(vault.STATE)
    state_text = vault.read(state_path)
    machine = "" if project.project_id == vault.UNASSIGNED_ID else vault.machine_facts()
    todos, _ = vault.parse_todos(vault.read(project.rel(vault.TODO)))
    overdue = []
    due = []
    for todo in todos:
        if todo.overdue(today):
            overdue.append(todo)
        elif todo.due(today):
            due.append(todo)
    if not state_text.strip() and not machine and not due and not overdue and not warnings and not project_prompt:
        return ""
    blocks = [f"[工程记忆 · {project.name}（{project.project_id}）· 本项目第 {number} 次会话 · 读写方法见 agent-memory-vault Skill]"]
    if warnings:
        blocks.append("[记忆系统告警] 在本次汇报里转告用户：\n" + "\n".join(f"- {warning}" for warning in warnings))
    if project_prompt:
        cmd = memoryctl_command(actor)
        blocks.append(
            f"[新项目引导] 当前目录 {project_prompt} 看起来像独立项目，但还未登记进项目表。"
            "在本轮回复末尾顺带问用户一句：要为这个目录新建项目记忆、加入排除目录（不进记忆），还是先放「无归属」？"
            "（未得到用户同意前不要自行执行）\n"
            f'- 新建项目：{cmd} add-project <project_id> --name "<项目名>" --dir "{project_prompt}" --summary "<职责>"\n'
            f'- 排除目录：{cmd} exclude "{project_prompt}"\n'
            "（用户选「无归属」则无需操作；同一目录之后不再重复提醒。）"
        )
    if state_text.strip():
        body = index.split_title(state_text)[1]
        details = f"；{vault.state_room(state_text)}{state_repo_drift(project)}"
        if project.project_id == vault.UNASSIGNED_ID:
            # 无归属 gathers unrelated odds and ends; most of them have nothing to do with this session.
            command = f'{memoryctl_command(actor)} show "{state_path}"'
            blocks.append(f"现状摘要（每条只留第一句，全文：{command}{details}）：\n{first_sentences(body)}")
        else:
            blocks.append(f"现状（{state_path}{details}）：\n{body}")
        state_items, _ = vault.parse_state(state_text)
        for section, title, guide in (
            (vault.STATE_DOING_HEADING, "久未更新的「正在做」", STALE_DOING_GUIDE),
            (vault.STATE_FACTS_HEADING, "较久未核对的「环境事实」", STALE_FACT_GUIDE),
        ):
            stale = [item.line for item in state_items if item.section == section and item.stale(today)]
            if stale:
                blocks.append(f"{title}（{state_path}；{guide}）：\n" + "\n".join(stale))
    if machine:
        command = f'{memoryctl_command(actor)} show "{vault.UNASSIGNED.rel(vault.STATE)}"'
        blocks.append(f"整机环境事实（{vault.UNASSIGNED_NAME}现状，每条只留第一句，全文：{command}）：\n{first_sentences(machine)}")
    waiting = len(todos) - len(due) - len(overdue)
    if due:
        rest = f"，另有 {waiting} 条未到时机" if waiting else ""
        blocks.append(f"待办（{project.rel(vault.TODO)}{rest}；{TODO_GUIDE}）：\n" + "\n".join(todo.line for todo in due))
    if overdue:
        blocks.append(f"久放的待办（{project.rel(vault.TODO)}；{OVERDUE_GUIDE}）：\n" + "\n".join(todo.line for todo in overdue))
    return "\n".join(blocks)


def open_session(actor: str, session: str, project: vault.Project, conn, *,
                 project_prompt: str = "") -> tuple[str, dict[str, Any]]:
    """Number the session (a resumed one keeps its number), remember what it read, and give its brief."""
    number = state.start_session(conn, session, project.project_id) if session else state.session_count(conn, project.project_id) + 1
    for name in (vault.STATE, vault.TODO):
        state.record_read(conn, session, project.rel(name), vault.head_blob(project.rel(name)))
    warnings = alerts(conn)
    if project_prompt and state.has_item(conn, "project_prompt", vault.normalize_directory(project_prompt)):
        project_prompt = ""
    text = brief(project, number, dt.date.today(), actor, warnings, project_prompt=project_prompt)
    record: dict[str, Any] = {"number": number, "injected_bytes": len(text.encode("utf-8"))}
    if warnings:
        record["alerts"] = len(warnings)
    if project_prompt:
        record["project_prompt"] = project_prompt
    return text, record


def session_start(actor: str, payload: dict[str, Any], conn) -> dict[str, Any]:
    project = vault.resolve(cwd_of(payload))
    session = session_of(payload, actor)
    if models.provider("embedding") == "local":  # the first message's pointers get only the hook's short timeout
        local.warm()
    if session and not state.started(conn, session):
        return {"project_id": project.project_id, "deferred": True}
    text, record = open_session(actor, session, project, conn)
    if text:
        emit_context(actor, "SessionStart", text)
    return {"project_id": project.project_id, **record}


# ---- prompt-submit ------------------------------------------------------------------


def mentions(folded: str, keyword: str) -> bool:
    """Whether the casefolded message mentions the keyword, an ASCII one as a whole word (ui is not in build)."""
    keyword = keyword.casefold()
    if not keyword.isascii():
        return keyword in folded
    return re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", folded) is not None


def pointer_line(pointer: index.Pointer, actor: str) -> str:
    return (f'- [{pointer.day}] {pointer.passage}…：'
            f'{memoryctl_command(actor)} retrieve "关键词" --session {state.short_id(pointer.session)}')


def prompt_submit(actor: str, payload: dict[str, Any], conn) -> dict[str, Any]:
    prompt = str(payload.get("prompt") or "")
    stripped = prompt.strip()
    cwd = cwd_of(payload)
    projects = vault.projects()
    project = vault.resolve(cwd, projects)
    session = session_of(payload, actor)
    record: dict[str, Any] = {"project_id": project.project_id}
    if not stripped or stripped.startswith(HOST_NOTICE_PREFIXES):
        return {**record, "notice": True}
    lines: list[str] = []
    if session and not state.started(conn, session):
        # Only a session of its own: a fork or side thread is archived with the conversation it came from.
        if stripped == INCOGNITO_WORD and not payload.get("root_session_id"):
            try:
                state.mark_incognito(conn, session)
            except sqlite3.Error:
                emit_rejection(actor, INCOGNITO_FAILED)  # the word still never reaches the model
                raise
            emit_rejection(actor, INCOGNITO_STARTED)
            return {**record, "incognito": "started"}
        candidate = candidate_project_directory(cwd, projects) if project.project_id == vault.UNASSIGNED_ID else None
        text, opening = open_session(actor, session, project, conn, project_prompt=candidate or "")
        record.update(opening)
        if text:
            lines.append(text)

    seen_topics = {row["item"] for row in state.events(conn, session, "topic")}
    todos, _ = vault.parse_todos(vault.read(project.rel(vault.TODO)))
    folded = prompt.casefold()
    waiting = [t for t in todos if t.kind == "话题" and t.line not in seen_topics]
    topical = [t for t in waiting if any(mentions(folded, k) for k in t.keywords)]
    if len(topical) < len(waiting):
        # Wording its keywords did not foresee.  Without the API, the keywords are all there is.
        with contextlib.suppress(models.ModelUnavailable):
            close = index.close_todo_lines(conn, prompt, project_id=project.project_id)
            matched = [t for t in waiting if t.line in close and t not in topical]
            topical += matched
            if matched:
                record["topics_by_meaning"] = len(matched)
    # hosts/dsh/lifecycle.js finds where the brief ends by the headings [话题待办] and [记忆指针].
    if topical:
        lines.append(f"[话题待办]（{project.rel(vault.TODO)}；{TODO_GUIDE}）：")
        lines.extend(todo.line for todo in topical)
        for todo in topical:
            state.add_event(conn, session, "topic", todo.line)

    # Never point at what was pointed at before or at this session itself (nor a side-thread's root).
    exclude = {session} | {row["item"] for row in state.events(conn, session, "pointer")}
    if root := str(payload.get("root_session_id") or ""):
        exclude.add(state.session_key(actor, root))
    # A session close to everything is pointed at from many sessions and opened by none; it is noise.
    exclude.update(row["item"] for row in conn.execute(
        """SELECT item FROM events WHERE kind='pointer' AND item NOT IN (SELECT item FROM events WHERE kind='expanded')
           GROUP BY item HAVING COUNT(DISTINCT session) >= ?""", (HUB_POINTERS,)))
    try:
        found, best = index.pointers(conn, prompt, project_id=project.project_id, exclude=exclude)
        record.update(pointers=len(found), best=best)
    except models.ModelUnavailable:
        found = []
        record["pointers"] = "unavailable"
    if found:
        lines.append("[记忆指针] 以前可能谈过：")
        lines.extend(pointer_line(pointer, actor) for pointer in found)
        for pointer in found:
            state.add_event(conn, session, "pointer", pointer.session)
    if topical:
        record["topics"] = len(topical)
    if lines:
        emit_context(actor, "UserPromptSubmit", "\n".join(lines))
        if prompted := str(record.get("project_prompt") or ""):
            state.add_event_once(conn, session, "project_prompt", vault.normalize_directory(prompted))
    return record


# ---- incognito ----------------------------------------------------------------------------


INCOGNITO_WORD = "无痕"
INCOGNITO_STARTED = "这个会话已开启无痕：不读记忆、不存档。接着发消息就行。"
INCOGNITO_FAILED = "无痕没开成：记忆库暂时写不进去。新开个会话再发「无痕」吧。"
INCOGNITO_NOTE = "[无痕会话] 本会话不使用跨会话记忆：不要查找、读取或写入记忆库和会话存档，只依据本会话里的内容工作。"


def handle_incognito(actor: str, event: str, payload: dict[str, Any], conn) -> dict[str, Any] | None:
    """What an incognito session's hook does, or None for a session that is not one.

    A fork of an incognito session is incognito too.  The note, which keeps the model from going
    looking for memory under its other rules, comes with the first message after the incognito
    word (that word itself never reaches the model) and on every later start (resume, compaction),
    whose next message then gets none."""
    session = session_of(payload, actor)
    if not state.is_incognito(conn, session):
        root = str(payload.get("root_session_id") or "")
        if not session or not root or not state.is_incognito(conn, state.session_key(actor, root)):
            return None
        state.mark_incognito(conn, session)
    if event == "session-start" or (
        event == "prompt-submit" and not state.has_event(conn, session, "incognito-note")
    ):
        state.add_event(conn, session, "incognito-note")
        emit_context(actor, "SessionStart" if event == "session-start" else "UserPromptSubmit", INCOGNITO_NOTE)
    return {"incognito": True}


# ---- stop -------------------------------------------------------------------------------


@dataclass
class Sample:
    """The context size of one model request, or a compaction marker."""

    time: dt.datetime | None
    tokens: int = 0
    compacted: bool = False
    post_tokens: int = 0  # a compaction's resulting size when the host records it


def as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def claude_samples(path: Path) -> list[Sample]:
    """One response spans several assistant lines with one message id; its context is input plus both caches."""
    samples: list[Sample] = []
    by_id: dict[str, int] = {}
    for record in state.jsonl_records(path, ('"usage"', "compact_boundary")):
        stamp = state.record_time(record)
        if record.get("type") == "system" and record.get("subtype") == "compact_boundary":
            meta = record.get("compactMetadata")
            samples.append(Sample(stamp, compacted=True, post_tokens=as_int(meta.get("postTokens")) if isinstance(meta, dict) else 0))
            continue
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
            continue
        usage = message["usage"]
        tokens = sum(as_int(usage.get(key)) for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        message_id = str(message.get("id") or "")
        if message_id in by_id:
            samples[by_id[message_id]].tokens = tokens
            continue
        if message_id:
            by_id[message_id] = len(samples)
        samples.append(Sample(stamp, tokens))
    return samples


def codex_samples(path: Path) -> list[Sample]:
    samples: list[Sample] = []
    for record in state.jsonl_records(path, ("token_count", '"compacted"')):
        stamp = state.record_time(record)
        payload = record.get("payload")
        if record.get("type") == "compacted":
            samples.append(Sample(stamp, compacted=True))
        elif record.get("type") == "event_msg" and isinstance(payload, dict) and payload.get("type") == "token_count":
            info = payload.get("info")
            last = info.get("last_token_usage") if isinstance(info, dict) else None
            if isinstance(last, dict):
                samples.append(Sample(stamp, as_int(last.get("input_tokens"))))
    return samples


def dsh_samples(path: Path) -> list[Sample]:
    samples: list[Sample] = []
    for record in dsh.events(path, ('"assistant/message"', '"compaction/summary"')):
        stamp = state.epoch_ms(record.get("time"))
        usage = record.get("data", {}).get("usage") if isinstance(record.get("data"), dict) else None
        if record.get("type") == "compaction/summary":
            samples.append(Sample(stamp, compacted=True))
        elif record.get("type") == "assistant/message" and isinstance(usage, dict):
            samples.append(Sample(stamp, sum(as_int(usage.get(key)) for key in ("inputTokens", "cacheReadTokens", "cacheWriteTokens"))))
    return samples


def antigravity_samples(path: Path) -> list[Sample]:
    """Each model step's context and CHECKPOINT compaction boundaries."""
    samples: list[Sample] = []
    for record in state.jsonl_records(path, ('"input_tokens"', '"CHECKPOINT"')):
        kind = record.get("type")
        if kind == "CHECKPOINT":
            samples.append(Sample(state.parse_time(str(record.get("created_at") or "")), compacted=True))
        elif kind == "PLANNER_RESPONSE":
            tokens = as_int(record.get("input_tokens")) + as_int(record.get("cache_read_tokens"))
            samples.append(Sample(state.parse_time(str(record.get("created_at") or "")), tokens))
    return samples


def context_growth(samples: list[Sample], checkpoint: dt.datetime | None) -> int:
    """Tokens the context gained after the checkpoint.

    The first request is the opening context and never counts.  A compaction
    ends a stretch: its growth still counts, the drop does not, and the
    compacted size (or the next request's) is the new baseline.  Requests up
    to the checkpoint move the baseline, so only growth after it counts.
    """
    total = 0
    baseline: int | None = None
    latest: int | None = None
    for sample in samples:
        if sample.compacted:
            if baseline is not None and latest is not None:
                total += max(latest - baseline, 0)
            baseline = latest = sample.post_tokens or None
            continue
        if sample.tokens <= 0:  # Codex reports an empty request right after compacting
            continue
        if baseline is None or (checkpoint is not None and (sample.time is None or sample.time <= checkpoint)):
            baseline = sample.tokens
        latest = sample.tokens
    if baseline is not None and latest is not None:
        total += max(latest - baseline, 0)
    return total


def stop(actor: str, payload: dict[str, Any], conn) -> dict[str, Any]:
    nudge = config.section("nudge")
    if payload.get("stop_hook_active") is True:
        return {"skip": "stop_hook_active"}
    if not nudge["enabled"] or os.environ.get("AGENT_MEMORY_NO_NUDGE") == "1":
        return {"skip": "disabled"}
    given = str(payload.get("transcript_path") or "")
    transcript = state.transcript_path(given)
    session = session_of(payload, actor)
    if not session:
        return {"skip": "no_session"}
    if transcript is None:
        return {"skip": "no_transcript", "transcript_path": "missing_file" if given else "none"}
    checkpoint = state.last_event_time(conn, session, ("write", "nudge"))
    readers = {"claude": claude_samples, "codex": codex_samples, "dsh": dsh_samples, "antigravity": antigravity_samples}
    samples = readers[actor](transcript)
    growth = context_growth(samples, checkpoint)
    if growth < int(nudge["context_growth_tokens"]):
        return {"growth": growth}
    state.add_event(conn, session, "nudge")
    emit_block(actor, NUDGE.format(tokens=int(nudge["context_growth_tokens"])))
    return {"growth": growth, "decision": "block"}


HANDLERS = {"session-start": session_start, "prompt-submit": prompt_submit, "stop": stop}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if reconfigure := getattr(stream, "reconfigure", None):
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", choices=tuple(HANDLERS))
    parser.add_argument("--actor", choices=tuple(config.HOSTS), required=True)
    args = parser.parse_args(argv)
    record: dict[str, Any] = {"event": args.event, "actor": args.actor}
    started = time.monotonic()
    try:
        try:
            payload = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            payload = {}
        payload = host_payload(args.actor, args.event, sources.as_object(payload))
        if payload is None:
            return 0
        if vault.excluded(cwd_of(payload)):
            record["skip"] = "excluded"
        elif is_subagent(args.actor, payload):
            record["skip"] = "subagent"
        else:
            with contextlib.closing(state.connect()) as conn:
                handled = handle_incognito(args.actor, args.event, payload, conn)
                record.update(handled if handled is not None else HANDLERS[args.event](args.actor, payload, conn))
    except (Exception, SystemExit) as exc:  # noqa: BLE001  (a hook must never fail its host; a missing config exits)
        record["error"] = f"{type(exc).__name__}: {exc}"
    record["ms"] = round((time.monotonic() - started) * 1000)
    problem = record.get("error")
    try:
        # The scheduled run also reads this journal to tell when a host's hooks stopped running.
        if not state.log("hooks", record):
            problem = problem or f"cannot write the hook journal under {config.state_root()}"
    except (Exception, SystemExit) as exc:  # noqa: BLE001  (the journal's place is in the config, which may be what broke)
        problem = problem or f"{type(exc).__name__}: {exc}"
    if problem:
        # Exit 0 keeps the host going; stderr is where the host's hook log shows why memory stayed silent.
        print(f"agent-memory {args.event}: {problem}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

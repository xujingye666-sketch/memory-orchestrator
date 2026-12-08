"""The raw archive of host sessions, and search over it.

Hosts delete their transcripts (a removed session takes its transcript along), so
each session's cleaned conversation is copied to archive/<host>/<session id>.jsonl
under the state root: a head line, then one {kind, text, at} per entry.  These files
are the only copy once a transcript is gone.  The head names the session's parent and
role when someone other than the user started it (a sub-agent, a delegated task, a side
thread), and keeps its usage (models, tools, tokens).  The chunks, terms, profiles and
links in the state database are derived from these files.

Search fuses keyword (BM25 over Chinese bigrams) and vector rankings, then lets the
configured rerank API, if any, order the best candidates.  It reads the user's own
sessions and their side threads; sub-agents and delegated tasks only when asked.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import math
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from compression import zstd
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import memory_antigravity as antigravity
import memory_config as config
import memory_index as index
import memory_models as models
import memory_state as state
import memory_transcripts as sources
import memory_vault as vault

CHUNK_CHARS = 900
OVERLAP_CHARS = 100
QUESTION_CHARS = 120  # how much of its question a later window of a turn repeats, or a short reply says nothing
RANKED = 50
CANDIDATES = 30
TITLE_CHARS = 120
# One bad file must not hold up the others; a cut-off compressed transcript ends in EOFError.
UNREADABLE = (OSError, ValueError, LookupError, AttributeError, TypeError, EOFError, zstd.ZstdError)


def archive_root() -> Path:
    return config.state_root() / "archive"


def archive_path(session: str) -> Path:
    host, _, session_id = session.partition(":")
    return archive_root() / host / f"{session_id}.jsonl"


def _replace_archive(path: Path, head: dict, entries: list[dict]) -> None:
    data = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in (head, *entries))
    state.replace_file(path, data.encode("utf-8"))


def signature(entry: dict) -> tuple:
    """What tells an entry read again from the same one archived before: a command by its start and an error by its
    end, as an archive written before a cleaning rule changed cut them from texts the rule now shortens."""
    text = entry["text"]
    mark = text[:60] if entry["kind"] == sources.COMMAND else text[-60:] if entry["kind"] == sources.ERROR else text
    return entry["kind"], mark, entry["at"]


def merge_entries(previous: list[dict], current: list[dict]) -> list[dict]:
    """Keep both histories in order, sharing the entries that can be aligned between them (as now read)."""
    if current[:len(previous)] == previous:
        return current
    merged: list[dict] = []
    old_end = new_end = 0
    matcher = SequenceMatcher(None, [signature(entry) for entry in previous], [signature(entry) for entry in current], autojunk=False)
    for old_start, new_start, length in matcher.get_matching_blocks():
        # Insert new entries before the shared block, including between existing Antigravity turns.
        merged.extend(previous[old_end:old_start])
        merged.extend(current[new_end:new_start + length])
        old_end, new_end = old_start + length, new_start + length
    return merged


def merge_usage(previous: dict, current: dict) -> dict:
    """Usage of a session read again: what a host pruned from its transcript still counts."""
    merged = {}
    for group in sorted(set(previous) | set(current)):
        old, new = previous.get(group) or {}, current.get(group) or {}
        merged[group] = {key: max(old.get(key, 0), new.get(key, 0)) for key in sorted(set(old) | set(new))}
    return merged


def write_archive(transcript: sources.Transcript, session: sources.Session) -> bool:
    """Update the cleaned conversation without losing entries pruned by the host."""
    archive_key = transcript.archive_key
    path = archive_path(archive_key)
    if not session.entries:
        return False
    try:
        previous_head, *previous = archive_records(path)
    except FileNotFoundError:
        previous_head, previous = {}, []
    started = previous_head.get("started") or (session.started.isoformat() if session.started else "")
    head = {"session": archive_key, "cwd": previous_head.get("cwd") or session.cwd, "started": started}
    for key, value in (("project", previous_head.get("project")), ("parent", session.parent or previous_head.get("parent")),
                       ("role", session.role or previous_head.get("role")),
                       ("usage", merge_usage(previous_head.get("usage") or {}, session.usage))):
        if value:
            head[key] = value
    entries = merge_entries(previous, session.entries)
    if head == previous_head and entries == previous:
        return False
    _replace_archive(path, head, entries)
    return True


def archive(conn: sqlite3.Connection, transcripts: list[sources.Transcript]) -> tuple[int, list[str]]:
    """Copy every session whose transcript changed; how many were written, and the errors."""
    with archive_lock():
        if upgrading := state.get_setting(conn, "archive:format") != ARCHIVE_FORMAT:
            sides = upgrade(conn, transcripts)
        written, errors = _archive(conn, transcripts)
        if upgrading:
            unmerge(sides)
            state.set_setting(conn, "archive:format", ARCHIVE_FORMAT)
        return written, errors


# Bump when what the archive keeps of a transcript changes: the next run cleans old archives by the new rules and
# reads every transcript still there again.
ARCHIVE_FORMAT = "3"


Sides = dict[str, dict[str, set[tuple]]]  # root archive -> side thread archive -> its entries' signatures


def upgrade(conn: sqlite3.Connection, transcripts: list[sources.Transcript]) -> Sides:
    """Bring archives written under older rules in line with the current ones, before the run that reads transcripts.

    Every entry goes through the cleaning a transcript gets now, and a Codex side conversation drops the history it
    inherited.  Then the run reads again every transcript whose conversation is archived, every one held out
    (excluded or incognito, so what it started is held out too) and every nested one not started by a conversation the
    user deleted, which fills in what older archives did not keep (skills, files, usage, nesting); entries a host has
    since pruned stay as cleaned here.  The Antigravity
    side threads once merged into their root are returned, to leave it once they are archived on their own."""
    sides: Sides = {}
    for transcript in transcripts:
        with contextlib.suppress(*UNREADABLE, sources.NotReady):
            if transcript.host == "antigravity" and sources.relation(transcript)[1] == sources.SIDE:
                root = f"antigravity:{antigravity.root_conversation(transcript.session_id)}"
                sides.setdefault(root, {})[transcript.archive_key] = {
                    signature(entry) for entry in sources.read_session(transcript).entries}
    for session, path in archive_files().items():
        try:
            head, *entries = archive_records(path)
        except UNREADABLE:
            continue  # archive-integrity reports it
        cleaned, role = [], head.get("role")
        for entry in entries:
            text = entry["text"]
            if session.startswith("codex:") and entry["kind"] == sources.USER:
                if text.startswith(sources.CODEX_SIDE_BOUNDARY):
                    cleaned, head["role"] = [], sources.SIDE
                    continue
                text = sources.codex_user_text(text)
            if text := sources.tidy(entry["kind"], text):
                cleaned.append({**entry, "text": text})
        if cleaned != entries or head.get("role") != role:
            if cleaned:
                _replace_archive(path, head, cleaned)
            else:
                vault.to_recycle_bin(path)
    known = {row[0] for row in conn.execute("SELECT session FROM archive_sources")}
    incognito, excluded = state.incognito_sessions(conn), vault.excluded_directories()
    deleted, nested = set(), []
    for transcript in transcripts:
        if archive_path(transcript.archive_key).is_file():
            conn.execute("DELETE FROM archive_sources WHERE session=?", (transcript.key,))
            continue
        try:
            role = sources.relation(transcript)[1]
            if role:
                nested.append(transcript)
            elif transcript.key in known:
                # Read before and not archived.  One held out is read again, so what it started is held out with it;
                # otherwise the user deleted it (or it was empty), and it stays as it is until it grows.
                if sources.lineage(transcript) & incognito or vault.excluded(sources.read_session(transcript).cwd, excluded):
                    conn.execute("DELETE FROM archive_sources WHERE session=?", (transcript.key,))
                else:
                    deleted.add(transcript.key)
        except (*UNREADABLE, sources.NotReady):
            continue
    for transcript in nested:
        try:
            held = bool(sources.lineage(transcript) & deleted)
            version = transcript.version()
        except (*UNREADABLE, sources.NotReady):
            continue
        if held:
            conn.execute("INSERT OR REPLACE INTO archive_sources VALUES (?, ?, ?)", (transcript.key, *version))
        else:
            conn.execute("DELETE FROM archive_sources WHERE session=?", (transcript.key,))
    conn.commit()
    return sides


def unmerge(sides: Sides) -> None:
    """Take out of their root the side threads that now have an archive of their own; the others stay where they are."""
    for root, threads in sides.items():
        moved = set().union(*(found for side, found in threads.items() if archive_path(side).is_file()))
        path = archive_path(root)
        if not moved or not path.is_file():
            continue
        try:
            head, *entries = archive_records(path)
        except UNREADABLE:
            continue
        kept = [entry for entry in entries if signature(entry) not in moved]
        if kept == entries:
            continue
        if kept:
            _replace_archive(path, head, kept)
        else:
            vault.to_recycle_bin(path)



@contextlib.contextmanager
def archive_lock():
    """Serialize the archive directory and its derived index across CLI and scheduled runs."""
    with state.lock("archive", timeout=60) as locked:
        if not locked:
            raise TimeoutError("存档正在更新，请稍后重试")
        yield


def _archive(conn: sqlite3.Connection, transcripts: list[sources.Transcript]) -> tuple[int, list[str]]:
    written = 0
    errors: list[str] = []
    excluded = vault.excluded_directories()
    incognito = state.incognito_sessions(conn)
    seen = {row["session"]: row for row in conn.execute("SELECT * FROM archive_sources")}
    changed = []
    for transcript in transcripts:
        try:
            version = transcript.version()
            row = seen.get(transcript.key)
            if not row or (row["modified"], row["size"]) != version:
                # A delegated task goes after the sessions that may name it: one named by an incognito session is hidden.
                changed.append((sources.relation(transcript)[1] == sources.DELEGATE, transcript, version))
        except UNREADABLE as exc:
            errors.append(f"{transcript.key}: {type(exc).__name__}: {exc}"[:300])
    for _, transcript, (modified, size) in sorted(changed, key=lambda item: item[0]):
        key = transcript.key
        try:
            if sources.lineage(transcript) & incognito:
                hide(conn, transcript, incognito)
            elif vault.excluded((session := sources.read_session(transcript)).cwd, excluded):
                withhold_delegates(conn, session, incognito)
            else:
                written += write_archive(transcript, session)
            conn.execute("INSERT OR REPLACE INTO archive_sources VALUES (?, ?, ?)", (key, modified, size))
            conn.commit()
        except sources.NotReady:
            continue
        except UNREADABLE as exc:  # one bad transcript or archive must not hold up the others
            errors.append(f"{key}: {type(exc).__name__}: {exc}"[:300])
    return written, errors


def hide(conn: sqlite3.Connection, transcript: sources.Transcript, incognito: set[str]) -> None:
    """Keep an incognito session out, and the sessions it started with it.

    The session counts as incognito itself from now on, so what it started, at any depth, is held out as its child.
    Its archive goes when it was written by a run that read the transcript just before its first message made it
    incognito; a fork sharing its origin's archive leaves that archive alone unless the origin is incognito."""
    if transcript.key not in incognito:
        state.mark_incognito(conn, transcript.key)
        incognito.add(transcript.key)
    owned = transcript.archive_key in incognito or transcript.archive_key == transcript.key
    if owned and archive_path(transcript.archive_key).is_file():
        _forget(conn, transcript.archive_key)
    with contextlib.suppress(sources.NotReady):
        withhold_delegates(conn, sources.read_session(transcript), incognito)


def withhold_delegates(conn: sqlite3.Connection, session: sources.Session, incognito: set[str]) -> None:
    """Keep out the tasks a session held out of memory handed to other hosts: they are its work, run elsewhere."""
    for entry in session.entries:
        if entry["kind"] == sources.CHILD and entry["text"] not in incognito:
            state.mark_incognito(conn, entry["text"])
            incognito.add(entry["text"])
            if archive_path(entry["text"]).is_file():
                _forget(conn, entry["text"])


def _forget(conn: sqlite3.Connection, session: str) -> None:
    """Drop a session's archive file and chunks; its source row stays, so only new activity archives it again."""
    path = archive_path(session)
    if path.is_file():
        vault.to_recycle_bin(path)
    drop_chunks(conn, session)
    conn.execute("DELETE FROM raw_files WHERE session=?", (session,))
    conn.execute("DELETE FROM raw_links WHERE parent=?", (session,))


def descendants(conn: sqlite3.Connection, session: str) -> list[str]:
    """The sessions nested under this one, at any depth."""
    rows = conn.execute("""WITH RECURSIVE nested(session) AS (
                               SELECT session FROM raw_files WHERE parent=?
                               UNION SELECT f.session FROM raw_files f JOIN nested n ON f.parent=n.session)
                           SELECT session FROM nested""", (session,))
    return [row[0] for row in rows]


def delete_session(conn: sqlite3.Connection, session: str) -> None:
    """Forget a session, the sessions nested under it, and their current source versions as one serialized operation.

    A fork's key names the archive of the conversation it was forked from, which holds the fork."""
    with archive_lock():
        transcripts = sources.find_transcripts()
        session = next((item.archive_key for item in transcripts if item.key == session), session)
        doomed = {session, *descendants(conn, session)}
        with conn:
            for transcript in transcripts:  # so a later scheduled run skips them unless they grow
                if transcript.archive_key in doomed:
                    with contextlib.suppress(OSError):
                        conn.execute("INSERT OR REPLACE INTO archive_sources VALUES (?, ?, ?)", (transcript.key, *transcript.version()))
            for each in doomed:
                _forget(conn, each)
            index.prune_vectors(conn)


def matching_sessions(conn: sqlite3.Connection, suffix: str) -> list[str]:
    """The archived session with this key, or else those whose key ends with what was given, such as the 8 characters a result shows."""
    sessions = [row["session"] for row in conn.execute("SELECT session FROM raw_files")]
    return [suffix] if suffix in sessions else [session for session in sessions if suffix and session.endswith(suffix)]


# ---- chunks ---------------------------------------------------------------------------


def is_interruption(entry: dict) -> bool:
    return entry["kind"] == sources.USER and entry["text"].startswith(sources.INTERRUPTED)


# Where a long text may be cut: after a paragraph, then after a sentence or a line.
SENTENCE_END_RE = re.compile(r"(?<=[。！？；\n])|(?<=[.!?;]\s)")
ERRORS_PER_TURN = 3
ERROR_CHARS = 240
FILES_PER_TURN = 8
# Bump when what chunk_entries makes changes, so every session is chunked again.
CHUNKING = "turns-talk-errors-files-1"


def paragraphs(text: str) -> list[str]:
    """The text in pieces that should stay whole: fenced code blocks, and paragraphs between blank lines."""
    pieces: list[str] = []
    current: list[str] = []
    fenced = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            if not fenced and current:
                pieces.append("".join(current))
                current = []
            current.append(line)
            if fenced:
                pieces.append("".join(current))
                current = []
            fenced = not fenced
        elif not fenced and not line.strip():
            current.append(line)
            pieces.append("".join(current))
            current = []
        else:
            current.append(line)
    if current:
        pieces.append("".join(current))
    return pieces


def split_text(text: str) -> list[str]:
    """Windows of at most CHUNK_CHARS, cut between paragraphs where it can, else between sentences, and as a last
    resort mid-text; each window after the first repeats up to OVERLAP_CHARS of whole pieces before it."""
    text = text.strip()
    if len(text) <= CHUNK_CHARS:
        return [text] if text else []
    units: list[str] = []
    for piece in paragraphs(text):
        if len(piece) <= CHUNK_CHARS:
            units.append(piece)
            continue
        for sentence in filter(None, SENTENCE_END_RE.split(piece)):
            step = CHUNK_CHARS - OVERLAP_CHARS
            units.extend(sentence[start:start + CHUNK_CHARS] for start in range(0, max(len(sentence) - OVERLAP_CHARS, 1), step))
    windows: list[str] = []
    current: list[str] = []
    for unit in units:
        if current and sum(map(len, current)) + len(unit) > CHUNK_CHARS:
            windows.append("".join(current))
            overlap: list[str] = []
            for previous in reversed(current):
                if sum(map(len, overlap)) + len(previous) > OVERLAP_CHARS:
                    break
                overlap.insert(0, previous)
            current = overlap if sum(map(len, overlap)) + len(unit) <= CHUNK_CHARS else []
        current.append(unit)
    windows.append("".join(current))
    return [window.strip() for window in windows if window.strip()]


def strip_patterns() -> list[re.Pattern]:
    patterns = []
    for pattern in config.section("archive")["strip_patterns"] or ():
        with contextlib.suppress(re.error, TypeError):
            patterns.append(re.compile(str(pattern)))
    return patterns


def chunking_stamp(strip: list[re.Pattern]) -> str:
    """What the chunks were made by; another stamp chunks every session again."""
    patterns = [pattern.pattern for pattern in strip]
    return hashlib.sha256(json.dumps([CHUNKING, patterns], ensure_ascii=False).encode()).hexdigest()[:16]


def chunk_entries(entries: list[dict], started: str, strip: list[re.Pattern] | None = None) -> list[tuple[str, int, str]]:
    """(day, turn, text) chunks for search: a turn's question and answers, what failed in it and which files it
    changed.  Its commands stay out: they crowded out the talk and matched queries by their paths.

    A reply too short to carry a topic ("继续", "2吧") is searched under the last question that carried one."""
    strip = strip or []
    chunks: list[tuple[str, int, str]] = []
    topic = ""
    for number, turn in enumerate(sources.group_turns(entries)):
        talk, errors, files = [], [], []
        for entry in turn:
            text = entry["text"]
            if entry["kind"] in sources.TALK:
                for pattern in strip:
                    text = pattern.sub("", text, count=1).strip()
                if text:
                    talk.append((entry["kind"], text))
            elif entry["kind"] == sources.ERROR and len(errors) < ERRORS_PER_TURN and all(text[-80:] != seen[-80:] for seen in errors):
                errors.append(text)
            elif entry["kind"] == sources.FILE and (name := Path(text.replace("\\", "/")).name) not in files and len(files) < FILES_PER_TURN:
                files.append(name)
        if not talk:
            continue
        question = talk[0][1] if talk[0][0] == sources.USER else ""
        lines = [f"{kind}：{text}" for kind, text in talk]
        if question and index.carries_topic(question):
            topic = question
        elif question and topic:
            lines[0] = f"{sources.USER}（接着：{topic[:60]}）：{question}"
            question = f"{topic[:80]} → {question}"
        lines += [f"{sources.ERROR}：{text[:ERROR_CHARS]}" for text in errors]
        if files:
            lines.append(f"改动：{'、'.join(files)}")
        when = state.parse_time(turn[0]["at"] or started)
        day = when.astimezone().date().isoformat() if when else ""
        context = f"{index.CONTINUED}{sources.USER}：{question[:QUESTION_CHARS]}\n" if question else ""
        for part, window in enumerate(split_text("\n".join(lines))):
            chunks.append((day, number, f"{context if part else ''}{window}"))
    return chunks


def profile(head: dict, entries: list[dict]) -> dict:
    """What a session used and changed, for its header, filters and the insights: the head's usage, and from its
    entries the skills (with how often), the files it changed, how many commands it ran and how many failed."""
    commands = errors = 0
    skills = Counter()
    files = {}
    for entry in entries:
        kind = entry["kind"]
        if kind == sources.COMMAND:
            commands += 1
        elif kind == sources.ERROR:
            errors += 1
        elif kind == sources.SKILL:
            skills[entry["text"]] += 1
        elif kind == sources.FILE:
            files[entry["text"]] = None
    found = dict(head.get("usage") or {})
    found["skills"] = dict(skills)
    found["files"] = list(files)
    found["commands"], found["errors"] = commands, errors
    return found


def drop_chunks(conn: sqlite3.Connection, session: str) -> None:
    conn.execute("DELETE FROM raw_terms WHERE rowid IN (SELECT id FROM raw_chunks WHERE session=?)", (session,))
    conn.execute("DELETE FROM raw_chunks WHERE session=?", (session,))


def terms(text: str) -> str:
    return " ".join(sorted(index.tokens(text)))


def archive_records(path: Path) -> Iterator[dict]:
    """Read and validate one record at a time, even when JSON text contains Unicode line separators."""
    have_header = False
    session = f"{path.parent.name}:{path.stem}"
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"第 {number} 行第 {exc.colno} 列的 JSON 无法解析") from exc
            if not have_header:
                if not isinstance(record, dict) or not isinstance(record.get("session"), str):
                    raise ValueError("缺少存档头")
                if record["session"] != session:
                    raise ValueError("存档头的会话编号与文件名不同")
                have_header = True
            elif not isinstance(record, dict) or any(not isinstance(record.get(key), str) for key in ("kind", "text", "at")):
                raise ValueError(f"第 {number} 行缺少有效的消息字段")
            yield record
    if not have_header:
        raise ValueError("缺少存档头")


def read_archive(path: Path) -> tuple[dict, list[dict]]:
    head, *entries = archive_records(path)
    return head, [entry for entry in entries if not is_interruption(entry)]


def utc_time(value: str) -> str:
    when = state.parse_time(value)
    return when.isoformat(timespec="seconds") if when else ""


def local_time(value: str) -> str:
    when = state.parse_time(value)
    return when.astimezone().isoformat(timespec="seconds") if when else ""


def session_summary(session: str, head: dict, entries: list[dict]) -> tuple[str, str, str, int]:
    """(title, started_utc, last_active_utc, user_turns) cached in raw_files."""
    started = str(head.get("started") or (entries[0]["at"] if entries else ""))
    # Merged forks can end with turns older than the origin's last one.
    latest = max((when for entry in entries if (when := state.parse_time(entry["at"])) is not None), default=None)
    question = next((entry["text"] for entry in entries if entry["kind"] == sources.USER), "")
    title = " ".join(question.split())[:TITLE_CHARS] or state.short_id(session)
    turns = sum(1 for entry in entries if entry["kind"] == sources.USER)
    started_utc = utc_time(started)
    last_utc = latest.isoformat(timespec="seconds") if latest is not None else started_utc
    return title, started_utc, last_utc, turns


def listing(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    """The archived sessions of each project, last active first, served from the raw_files cache; a nested session
    names its parent and role."""
    found: dict[str, list[dict]] = {}
    rows = conn.execute("SELECT * FROM raw_files ORDER BY last_active DESC, session DESC")
    for row in rows:
        held = json.loads(row["profile"] or "{}")
        found.setdefault(row["project_id"], []).append({
            "session": row["session"],
            "host": row["session"].partition(":")[0],
            "title": row["title"] or state.short_id(row["session"]),
            "started": local_time(row["started"]),
            "last_active": local_time(row["last_active"]),
            "turns": int(row["turns"]),
            "parent": row["parent"],
            "role": row["role"],
            "models": list(held.get("models") or {}),
            "skills": list(held.get("skills") or {}),
            "files": len(held.get("files") or ()),
        })
    return found


def described(conn: sqlite3.Connection, session: str) -> dict:
    """A session's place and profile: its parent and role, the sessions nested under it, and what it used and changed."""
    row = conn.execute("SELECT parent, role, profile FROM raw_files WHERE session=?", (session,)).fetchone()
    if row is None:
        return {}
    children = [{"session": child["session"], "role": child["role"], "title": child["title"]} for child in conn.execute(
        "SELECT session, role, title FROM raw_files WHERE parent=? ORDER BY started", (session,))]
    return {"parent": row["parent"], "role": row["role"], "children": children, **json.loads(row["profile"] or "{}")}


ROLE_NAMES = {sources.SUBAGENT: "子代理", sources.DELEGATE: "委派任务", sources.SIDE: "侧边对话"}


def header(conn: sqlite3.Connection, session: str) -> str:
    """One line on what a session was, for a search result: role, models, skills, files it changed, nested sessions."""
    found = described(conn, session)
    parts = []
    if role := ROLE_NAMES.get(found.get("role")):
        parent = found.get("parent")
        parts.append(role + (f"（属于 {state.short_id(parent)}）" if parent else ""))
    if found.get("models"):
        parts.append("、".join(found["models"]))
    if found.get("skills"):
        parts.append("技能 " + "、".join(found["skills"]))
    if files := found.get("files"):
        names = "、".join(Path(name.replace("\\", "/")).name for name in files[:5])
        parts.append(f"改了 {len(files)} 个文件：{names}{'…' if len(files) > 5 else ''}")
    if children := found.get("children"):
        parts.append(f"下挂 {len(children)} 个子会话")
    return " · ".join(parts)


def archive_paths() -> Iterator[Path]:
    return archive_root().glob("*/*.jsonl")


def archive_files() -> dict[str, Path]:
    return {f"{path.parent.name}:{path.stem}": path for path in archive_paths()}


def ranked(counts: Counter, sessions: Counter) -> list[dict]:
    return [{"name": name, "count": count, "sessions": sessions[name]} for name, count in counts.most_common()]


def insights(conn: sqlite3.Connection, since: dt.datetime | None, project_id: str = "") -> dict:
    """What the archived sessions active since then (all without) used, nested ones counted in: skills, tools and
    MCP servers, models, and tokens by host."""
    clauses, values = ["1=1"], []
    if since:
        clauses.append("last_active >= ?")
        values.append(since.astimezone(dt.UTC).isoformat(timespec="seconds"))
    if project_id:
        clauses.append("project_id = ?")
        values.append(project_id)
    counts = {name: Counter() for name in ("skills", "tools", "mcp", "models")}
    reach = {name: Counter() for name in counts}
    tokens: dict[str, Counter] = {}
    roles: Counter = Counter()
    for row in conn.execute(f"SELECT session, role, profile FROM raw_files WHERE {' AND '.join(clauses)}", values):
        held = json.loads(row["profile"] or "{}")
        roles[row["role"] or "own"] += 1
        used = {
            "skills": held.get("skills") or {},
            "tools": {},
            "mcp": Counter(),
            "models": held.get("models") or {},
        }
        for name, count in (held.get("tools") or {}).items():
            if name.startswith("mcp__"):
                used["mcp"][name.split("__")[1]] += count
            else:
                used["tools"][name] = count
        for group, found in used.items():
            counts[group].update(found)
            reach[group].update(found.keys())
        tokens.setdefault(row["session"].partition(":")[0], Counter()).update(held.get("tokens") or {})
    return {
        "sessions": dict(roles),
        **{group: ranked(counts[group], reach[group]) for group in counts},
        "tokens": {host: dict(found) for host, found in sorted(tokens.items())},
    }


def integrity(conn: sqlite3.Connection) -> dict:
    """Check archive files and their index without refreshing either."""
    with archive_lock():
        indexed = {row["session"] for row in conn.execute("SELECT session FROM raw_files")}
        files = archive_files()
        issues: list[dict[str, str]] = []
        for session, path in sorted(files.items()):
            try:
                for _ in archive_records(path):
                    pass
            except UNREADABLE as exc:
                issues.append({"session": session, "kind": "unreadable", "detail": str(exc)})
                continue
            if session not in indexed:
                issues.append({"session": session, "kind": "unindexed", "detail": "存档存在，尚未进入索引"})
        for session in sorted(indexed - files.keys()):
            issues.append({"session": session, "kind": "missing", "detail": "索引中的存档文件已缺失"})
        return {"files": len(files), "indexed": len(indexed), "issues": issues}


def refresh(conn: sqlite3.Connection) -> int:
    """Bring the chunks in line with the archive files and the project table; how many files were read again."""
    with archive_lock():
        return _refresh(conn)


def attribute(cwd: str, assigned: str, projects: list[vault.Project]) -> str:
    """The project a session belongs to: the one it was put under while that project exists, else its directory's."""
    if assigned and (assigned == vault.UNASSIGNED_ID or any(project.project_id == assigned for project in projects)):
        return assigned
    return vault.resolve(cwd, projects).project_id


def assign(conn: sqlite3.Connection, session: str, project_id: str) -> None:
    """Put an archived session under a project; naming the project of its directory goes back to that.

    The choice is kept in the archive's head line, so it outlives index rebuilds and comes back with a backup."""
    with archive_lock():
        path = archive_path(session)
        head, *entries = archive_records(path)
        if project_id == vault.resolve(str(head.get("cwd") or "")).project_id:
            head.pop("project", None)
        else:
            head["project"] = project_id
        _replace_archive(path, head, entries)
        # Another id of the same length leaves the file's size, by which a refresh tells a change, as it was.
        conn.execute("UPDATE raw_files SET assigned=? WHERE session=?", (head.get("project", ""), session))
        _refresh(conn)


def _refresh(conn: sqlite3.Connection) -> int:
    strip = strip_patterns()
    stamp = chunking_stamp(strip)
    rechunk = state.get_setting(conn, "chunks:stamp") != stamp
    known = dict(conn.execute("SELECT session, size FROM raw_files"))
    files = archive_files()
    reindexed = 0
    excluded = vault.excluded_directories()
    removed = False
    for session, path in files.items():
        try:
            size = path.stat().st_size
            if known.get(session) == size and not rechunk:
                continue
            head, entries = read_archive(path)
            cwd = str(head.get("cwd") or "")
            turn_chunks = chunk_entries(entries, str(head.get("started") or ""), strip)
            title, started, last_active, turns = session_summary(session, head, entries)
            found = json.dumps(profile(head, entries), ensure_ascii=False)
        except UNREADABLE as exc:
            state.log("index", {"skipped": str(path), "error": f"{type(exc).__name__}: {exc}"})
            continue
        if vault.excluded(cwd, excluded):
            _forget(conn, session)
            removed = True
            continue
        with conn:
            drop_chunks(conn, session)
            for seq, (day, turn, text) in enumerate(turn_chunks):
                cursor = conn.execute("INSERT INTO raw_chunks (session, seq, turn, day, text, sha) VALUES (?, ?, ?, ?, ?, ?)",
                                      (session, seq, turn, day, text, index.text_sha("", text)))
                conn.execute("INSERT INTO raw_terms (rowid, terms) VALUES (?, ?)", (cursor.lastrowid, terms(text)))
            conn.execute("DELETE FROM raw_links WHERE parent=?", (session,))
            conn.executemany("INSERT OR IGNORE INTO raw_links VALUES (?, ?)",
                             [(session, entry["text"]) for entry in entries if entry["kind"] == sources.CHILD])
            conn.execute(
                "INSERT OR REPLACE INTO raw_files (session, size, cwd, assigned, project_id, title, started, last_active, turns, "
                "parent, role, profile) VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)",
                (session, size, cwd, str(head.get("project") or ""), title, started, last_active, turns,
                 str(head.get("parent") or ""), str(head.get("role") or ""), found),
            )
        reindexed += 1
    for session in known.keys() - files.keys():
        _forget(conn, session)
        removed = True
    removed = place(conn, excluded) or removed
    if removed:
        index.prune_vectors(conn)
    state.set_setting(conn, "chunks:stamp", stamp)
    conn.commit()
    return reindexed


def place(conn: sqlite3.Connection, excluded: list[str]) -> bool:
    """Give every session its parent and project, and drop those 排除目录 keeps out; whether any was dropped.

    A delegated task's parent is the session whose output named it.  A nested session belongs to its root's project
    and goes with its root out of memory; 排除目录 means out of memory, also what was archived before.  A session
    anything above it is incognito goes too, also one archived before that was known."""
    conn.execute("""UPDATE raw_files SET parent = COALESCE(
                        (SELECT l.parent FROM raw_links l JOIN raw_files p ON p.session = l.parent
                         WHERE l.child = raw_files.session ORDER BY l.parent LIMIT 1), '')
                    WHERE role = ?""", (sources.DELEGATE,))
    rows = {row["session"]: row for row in conn.execute("SELECT session, cwd, assigned, project_id, parent FROM raw_files")}
    projects = vault.projects()
    incognito = state.incognito_sessions(conn)
    removed = False
    for session, row in rows.items():
        root, seen = row, {session}
        hidden = session in incognito
        while not hidden and (parent := rows.get(root["parent"])) is not None and parent["session"] not in seen:
            root = parent
            seen.add(root["session"])
            hidden = root["session"] in incognito
        # The root's own parent may be an incognito session, never archived.
        hidden = hidden or root["parent"] in incognito
        if hidden or vault.excluded(row["cwd"], excluded) or (root["cwd"] != row["cwd"] and vault.excluded(root["cwd"], excluded)):
            if hidden and session not in incognito:
                state.mark_incognito(conn, session)
            _forget(conn, session)
            removed = True
            continue
        project_id = attribute(root["cwd"], root["assigned"], projects)
        if project_id != row["project_id"]:
            conn.execute("UPDATE raw_files SET project_id=? WHERE session=?", (project_id, session))
    return removed


# ---- search -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Narrowing:
    """Which sessions a search reads besides the project, session and dates: by what their profile holds, and whether
    sub-agents and delegated tasks count (only a session named outright is read whatever its role)."""
    host: str = ""
    skill: str = ""
    file: str = ""  # part of a changed file's path
    model: str = ""  # part of a model's name
    nested: bool = False


def scope(project_id: str, session: str, window: tuple[dt.date, dt.date] | None,
          narrowing: Narrowing = Narrowing()) -> tuple[str, list[str]]:
    """The SQL filter on raw_chunks c joined with raw_files f."""
    clauses, values = ["1=1"], []
    if project_id:
        clauses.append("f.project_id=?")
        values.append(project_id)
    if session:
        clauses.append("f.session=?")
        values.append(session)
    elif not narrowing.nested:
        clauses.append("f.role IN (?, ?)")
        values.extend(sources.CONVERSATION_ROLES)
    if window:
        clauses.append("c.day BETWEEN ? AND ?")
        values.extend(day.isoformat() for day in window)
    if narrowing.host:
        clauses.append("f.session LIKE ?")
        values.append(f"{narrowing.host}:%")
    if narrowing.skill:
        clauses.append("EXISTS (SELECT 1 FROM json_each(f.profile, '$.skills') WHERE key = ? COLLATE NOCASE)")
        values.append(narrowing.skill)
    if narrowing.file:
        clauses.append("EXISTS (SELECT 1 FROM json_each(f.profile, '$.files') WHERE replace(value, char(92), '/') LIKE ?)")
        values.append(f"%{narrowing.file.replace(chr(92), '/')}%")
    if narrowing.model:
        clauses.append("EXISTS (SELECT 1 FROM json_each(f.profile, '$.models') WHERE key LIKE ?)")
        values.append(f"%{narrowing.model}%")
    return " AND ".join(clauses), values


def keyword_ranking(conn: sqlite3.Connection, query: str, where: str, values: list[str]) -> list[int]:
    wanted = index.tokens(query)
    if not wanted:
        return []
    match = " OR ".join('"' + token.replace('"', "") + '"' for token in sorted(wanted))
    return [row["id"] for row in conn.execute(
        f"SELECT c.id FROM raw_terms t JOIN raw_chunks c ON c.id=t.rowid JOIN raw_files f ON f.session=c.session "
        f"WHERE raw_terms MATCH ? AND {where} ORDER BY bm25(raw_terms) LIMIT {RANKED}", (match, *values))]


def vector_ranking(conn: sqlite3.Connection, query: str, where: str, values: list[str]) -> list[int]:
    """Raises ModelUnavailable when the API cannot be reached."""
    rows = conn.execute(
        f"SELECT c.id, v.vector FROM raw_chunks c JOIN raw_files f ON f.session=c.session "
        f"JOIN vectors v ON v.sha=c.sha AND v.model=? WHERE {where}", (models.vector_model(), *values)).fetchall()
    if not rows:
        return []
    wanted = index.query_vector(query, timeout=5)
    scored = [(math.sumprod(wanted, index.unpack(row["vector"])), row["id"]) for row in rows]
    return [chunk for _, chunk in sorted(scored, reverse=True)[:RANKED]]


def search(conn: sqlite3.Connection, query: str, *, project_id: str = "", session: str = "", limit: int = 5,
           window: tuple[dt.date, dt.date] | None = None, narrowing: Narrowing = Narrowing()) -> tuple[list[sqlite3.Row], bool, bool]:
    """The best chunks for a query, whether vectors took part and whether the rerank API did."""
    where, values = scope(project_id, session, window, narrowing)
    rankings = [keyword_ranking(conn, query, where, values)]
    semantic = False
    try:
        if ranking := vector_ranking(conn, query, where, values):
            rankings.append(ranking)
            semantic = True
    except models.ModelUnavailable:
        pass
    fused = index.fuse(rankings)
    if not fused:
        return [], semantic, False
    marks = ",".join("?" for _ in fused)
    rows = {row["id"]: row for row in conn.execute(
        f"SELECT c.*, f.project_id FROM raw_chunks c JOIN raw_files f ON f.session=c.session WHERE c.id IN ({marks})", fused)}
    # A resumed or forked session repeats its parent's turns; one copy is enough, and copies take no candidate's place.
    best: dict[str, sqlite3.Row] = {}
    for chunk in fused:
        row = rows[chunk]
        best.setdefault(row["sha"], row)
    ordered = list(best.values())[:CANDIDATES]
    try:
        ranks = models.rerank(query, [row["text"] for row in ordered], limit)
    except models.ModelUnavailable as exc:
        state.log("index", {"rerank": str(exc)[:300]})
        state.set_setting(conn, "rerank:error", exc.reason)
        state.set_setting(conn, "rerank:failures", str(int(state.get_setting(conn, "rerank:failures") or 0) + 1))
        ranks = None
    else:
        state.set_setting(conn, "rerank:failures", "0")
    return ([ordered[position] for position in ranks] if ranks else ordered[:limit]), semantic, bool(ranks)

"""The raw archive of host sessions, and search over it.

Hosts delete their transcripts (a removed session takes its transcript along), so
each session's cleaned conversation is copied to archive/<host>/<session id>.jsonl
under the state root: a head line, then one {kind, text, at} per entry.  These files
are the only copy once a transcript is gone.  The chunks and terms in the state
database are derived from them.

Search fuses keyword (BM25 over Chinese bigrams) and vector rankings, then lets the
configured rerank API, if any, order the best candidates.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import sqlite3
from collections.abc import Iterator
from difflib import SequenceMatcher
from pathlib import Path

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
UNREADABLE = (OSError, ValueError, LookupError, AttributeError, TypeError)  # one bad file must not hold up the others


def archive_root() -> Path:
    return config.state_root() / "archive"


def archive_path(session: str) -> Path:
    host, _, session_id = session.partition(":")
    return archive_root() / host / f"{session_id}.jsonl"


def _replace_archive(path: Path, head: dict, entries: list[dict]) -> None:
    data = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in (head, *entries))
    state.replace_file(path, data.encode("utf-8"))


def merge_entries(previous: list[dict], current: list[dict]) -> list[dict]:
    """Keep both histories in order, sharing the entries that can be aligned between them."""
    if current[:len(previous)] == previous:
        return current

    def keys(entries: list[dict]) -> list[tuple]:
        return [(entry["kind"], entry["text"], entry["at"]) for entry in entries]

    merged: list[dict] = []
    old_end = new_end = 0
    for old_start, new_start, length in SequenceMatcher(None, keys(previous), keys(current), autojunk=False).get_matching_blocks():
        # Insert new entries before the shared block, including between existing Antigravity turns.
        merged.extend(previous[old_end:old_start])
        merged.extend(current[new_end:new_start])
        merged.extend(previous[old_start:old_start + length])
        old_end, new_end = old_start + length, new_start + length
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
    if project := previous_head.get("project"):
        head["project"] = project
    entries = merge_entries(previous, session.entries)
    if head == previous_head and entries == previous:
        return False
    _replace_archive(path, head, entries)
    return True


def archive(conn: sqlite3.Connection, transcripts: list[sources.Transcript]) -> tuple[int, list[str]]:
    """Copy every root session whose transcript changed; how many were written, and the errors."""
    with archive_lock():
        return _archive(conn, transcripts)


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
    for transcript in transcripts:
        key = transcript.key
        try:
            modified, size = transcript.version()
            row = seen.get(key)
            if row and (row["modified"], row["size"]) == (modified, size):
                continue
            if sources.is_root(transcript) and sources.lineage(transcript) & incognito:
                # Archived by a run that read the transcript just before its first message made it incognito.
                if transcript.archive_key in incognito and archive_path(transcript.archive_key).is_file():
                    _forget(conn, transcript.archive_key)
            elif sources.is_root(transcript):
                session = sources.read_session(transcript)
                written += not vault.excluded(session.cwd, excluded) and write_archive(transcript, session)
            conn.execute("INSERT OR REPLACE INTO archive_sources VALUES (?, ?, ?)", (key, modified, size))
            conn.commit()
        except sources.NotReady:
            continue
        except UNREADABLE as exc:  # one bad transcript or archive must not hold up the others
            errors.append(f"{key}: {type(exc).__name__}: {exc}"[:300])
    return written, errors


def _forget(conn: sqlite3.Connection, session: str) -> None:
    """Drop a session's archive file and chunks; its source row stays, so only new activity archives it again."""
    path = archive_path(session)
    if path.is_file():
        vault.to_recycle_bin(path)
    drop_chunks(conn, session)
    conn.execute("DELETE FROM raw_files WHERE session=?", (session,))


def delete_session(conn: sqlite3.Connection, session: str) -> None:
    """Forget a session and its current source versions as one serialized operation.

    A fork's key names the archive of the conversation it was forked from, which holds the fork."""
    with archive_lock():
        transcripts = sources.find_transcripts()
        session = next((item.archive_key for item in transcripts if item.key == session), session)
        with conn:
            for transcript in transcripts:  # so a later scheduled run skips them unless they grow
                if transcript.archive_key == session:
                    with contextlib.suppress(OSError):
                        conn.execute("INSERT OR REPLACE INTO archive_sources VALUES (?, ?, ?)", (transcript.key, *transcript.version()))
            _forget(conn, session)
            index.prune_vectors(conn)


def matching_sessions(conn: sqlite3.Connection, suffix: str) -> list[str]:
    """The archived session with this key, or else those whose key ends with what was given, such as the 8 characters a result shows."""
    sessions = [row["session"] for row in conn.execute("SELECT session FROM raw_files")]
    return [suffix] if suffix in sessions else [session for session in sessions if suffix and session.endswith(suffix)]


# ---- chunks ---------------------------------------------------------------------------


def windows(text: str) -> list[str]:
    step = CHUNK_CHARS - OVERLAP_CHARS
    return [text[start : start + CHUNK_CHARS] for start in range(0, max(len(text) - OVERLAP_CHARS, 1), step)] if text else []


def is_interruption(entry: dict) -> bool:
    return entry["kind"] == sources.USER and entry["text"].startswith(sources.INTERRUPTED)


def chunk_entries(entries: list[dict], started: str) -> list[tuple[str, str]]:
    """(day, text) chunks by turn: a question with its answers, and apart from those what it ran and what failed."""
    chunks: list[tuple[str, str]] = []
    for turn in sources.group_turns(entries):
        question = turn[0]["text"] if turn[0]["kind"] == sources.USER else ""
        when = state.parse_time(turn[0]["at"] or started)
        day = when.astimezone().date().isoformat() if when else ""
        talk = [f"{e['kind']}：{e['text']}" for e in turn if e["kind"] not in (sources.COMMAND, sources.ERROR)]
        evidence = [f"{e['kind']}：{e['text']}" for e in turn if e["kind"] in (sources.COMMAND, sources.ERROR)]
        context = f"{index.CONTINUED}{sources.USER}：{question[:QUESTION_CHARS]}\n"
        for number, window in enumerate(windows("\n".join(talk))):
            chunks.append((day, f"{context if number else ''}{window}"))
        for window in windows("\n".join(evidence)):
            chunks.append((day, context + window))
    return chunks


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
    """The archived sessions of each project, last active first, served from the raw_files cache."""
    found: dict[str, list[dict]] = {}
    rows = conn.execute(
        "SELECT session, project_id, title, started, last_active, turns FROM raw_files ORDER BY last_active DESC, session DESC"
    )
    for row in rows:
        found.setdefault(row["project_id"], []).append({
            "session": row["session"],
            "host": row["session"].partition(":")[0],
            "title": row["title"] or state.short_id(row["session"]),
            "started": local_time(row["started"]),
            "last_active": local_time(row["last_active"]),
            "turns": int(row["turns"]),
        })
    return found


def archive_paths() -> Iterator[Path]:
    return archive_root().glob("*/*.jsonl")


def archive_files() -> dict[str, Path]:
    return {f"{path.parent.name}:{path.stem}": path for path in archive_paths()}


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
    known = {row["session"]: row for row in conn.execute("SELECT * FROM raw_files")}
    files = archive_files()
    reindexed = 0
    excluded = vault.excluded_directories()
    projects = vault.projects()
    removed = False
    for session, path in files.items():
        row = known.get(session)
        try:
            size = path.stat().st_size
            if row and row["size"] == size:
                continue
            head, entries = read_archive(path)
            cwd = str(head.get("cwd") or "")
            assigned = str(head.get("project") or "")
            turn_chunks = chunk_entries(entries, str(head.get("started") or ""))
            title, started, last_active, turns = session_summary(session, head, entries)
        except UNREADABLE as exc:
            state.log("index", {"skipped": str(path), "error": f"{type(exc).__name__}: {exc}"})
            continue
        if vault.excluded(cwd, excluded):
            _forget(conn, session)
            removed = True
            continue
        with conn:
            drop_chunks(conn, session)
            for seq, (day, text) in enumerate(turn_chunks):
                cursor = conn.execute("INSERT INTO raw_chunks (session, seq, day, text, sha) VALUES (?, ?, ?, ?, ?)",
                                      (session, seq, day, text, index.text_sha("", text)))
                conn.execute("INSERT INTO raw_terms (rowid, terms) VALUES (?, ?)", (cursor.lastrowid, terms(text)))
            conn.execute(
                "INSERT OR REPLACE INTO raw_files (session, size, cwd, assigned, project_id, title, started, last_active, turns) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session, size, cwd, assigned, attribute(cwd, assigned, projects), title, started, last_active, turns),
            )
        reindexed += 1
    for session in known.keys() - files.keys():
        _forget(conn, session)
        removed = True
    for row in conn.execute("SELECT session, cwd, assigned, project_id FROM raw_files").fetchall():
        if vault.excluded(row["cwd"], excluded):  # 排除目录 means out of memory, also what was archived before
            _forget(conn, row["session"])
            removed = True
            continue
        project_id = attribute(row["cwd"], row["assigned"], projects)
        if project_id != row["project_id"]:
            conn.execute("UPDATE raw_files SET project_id=? WHERE session=?", (project_id, row["session"]))
    if removed:
        index.prune_vectors(conn)
    conn.commit()
    return reindexed


# ---- search -----------------------------------------------------------------------------


def scope(project_id: str, session: str, window: tuple[dt.date, dt.date] | None) -> tuple[str, list[str]]:
    """The SQL filter on raw_chunks c joined with raw_files f."""
    clauses, values = ["1=1"], []
    if project_id:
        clauses.append("f.project_id=?")
        values.append(project_id)
    if session:
        clauses.append("f.session=?")
        values.append(session)
    if window:
        clauses.append("c.day BETWEEN ? AND ?")
        values.extend(day.isoformat() for day in window)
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
           window: tuple[dt.date, dt.date] | None = None) -> tuple[list[sqlite3.Row], bool, bool]:
    """The best chunks for a query, whether vectors took part and whether the rerank API did."""
    where, values = scope(project_id, session, window)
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

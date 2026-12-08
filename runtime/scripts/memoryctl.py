#!/usr/bin/env python3
"""memoryctl: read and write the shared Agent Memory Vault.

    show <路径|project_id>        print a memory file (or a project's 现状 and 待办) and remember what was read
    read-file <路径>               read a Markdown file and its revision for a desktop edit
    save --file <路径> ...        check, commit and index 现状 / 待办 / 项目表 files this session changed
    save --stdin-json            check and commit versioned desktop edits sent on stdin
    retrieve "关键词" [--json]    search the raw archive of the sessions, 现状 and 待办 by keywords and meaning
    retrieve "关键词" --session <会话 id 末尾>  search one archived session only
    retrieve "关键词" [--host H] [--skill S] [--file F] [--model M] [--nested]
                                 only sessions of a host, that used a skill or model or changed a file; --nested also
                                 searches sub-agents and delegated tasks
    overview                     every project's 待办 (with whether each is due), 现状 size and archived sessions, as JSON
    show-session <会话 id 末尾>    print one archived session as JSON, with its profile and nested sessions
    show-session <会话 id 末尾> --turn N [--around K]  print turn N and K turns either side as text
    delete-archive <会话 id 末尾>  delete one session, and those nested under it, from the raw archive
    move-session <project_id> [--session <会话 id 末尾>]  put this (or an archived) session under another project;
                                 naming its directory's project undoes it
    add-project <id> --name --dir ... [--summary]     add a project-table row with an empty 现状 and 待办
    update-project <id> --name --dir ... [--summary]  rewrite the name, directories and 职责 of a project-table row
    remove-project <project_id>  delete its 现状 and 待办 and drop its table row; its archive goes to 无归属
    exclude <目录> / include <目录>  keep a directory's sessions out of memory, or let them back in
    rollback <project_id> [--dry-run] [--json]  restore 现状/待办 before the last change and forget its session
    sync [--quick] [--json]      copy changed host sessions to the raw archive and embed what is new (the scheduled task)
    backup                        replace the package in backup_root now (the scheduled task does it daily)
    archive-integrity             check archive files against their indexes without refreshing them
    system                        format checks and archive status for the desktop, as JSON
    index                        rebuild the search index and embed everything without a vector
    check                        check every memory file and that the Vault has nothing uncommitted
    insights [--days N] [--project-id P]  skills, tools, MCP, models and tokens of the sessions active in the last N
                                 days (all with 0), and how memory served them, as JSON
    stats                        totals, then per week the share of sessions that wrote or retrieved, pointers opened, nudges answered
    setup [--home] [--vault] [--hosts a,b] [--no-task] [--verify] [--json]
                                 install or repair this machine's memory system (--verify only reports what differs)
    setup-info [--home]          what the first-run wizard needs: install state, suggested Vault, installed hosts
    doctor [--json]              whether installation, Vault, archiving, hooks and pointers work
    models download <id> | probe | warm | stop   the bundled local models
    retrieval [show | set | calibrate]  embedding and rerank choices as JSON; set reads them on stdin

Run from inside an incognito session, every command is refused.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

# The embeddable Python leaves a script's own directory off the path; the Runtime's modules import each other.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import memory_config as config
import memory_index as index
import memory_local as local
import memory_models as models
import memory_raw as raw
import memory_setup as setup
import memory_state as state
import memory_sync as sync
import memory_transcripts as sources
import memory_vault as vault


class UsageError(Exception):
    """A mistake in the command line, printed as it is instead of a traceback."""


@contextlib.contextmanager
def save_lock():
    with state.lock("save", timeout=60) as locked:
        if not locked:
            raise UsageError("另一个会话正在修改记忆库，请稍后重试")
        yield


def vault_rel(value: str) -> str:
    """A path given absolute or relative to the Vault, as a Vault-relative path inside it."""
    try:
        rel = vault.rel(vault.root() / value)
    except ValueError:
        rel = "."
    if rel == ".":
        raise UsageError(f"{value}：不在记忆库 {vault.root()} 里")
    return rel


# ---- show -------------------------------------------------------------------------


def cmd_show(args, conn) -> int:
    session = state.session_key(args.actor)
    project = vault.project(args.target) if "/" not in args.target and "\\" not in args.target and not args.target.endswith(".md") else None
    targets = [project.rel(vault.STATE), project.rel(vault.TODO)] if project else [vault_rel(args.target)]
    for rel in targets:
        path = vault.root() / rel
        text = path.read_text(encoding="utf-8") if path.is_file() else None
        room = f"（{vault.state_room(text)}）" if text is not None and rel.endswith(vault.STATE) else ""
        print(f"===== {rel}{room} =====")
        print(text if text is not None else "（不存在）")
        state.record_read(conn, session, rel, vault.head_blob(rel))
        if any(row["item"] == rel for row in state.events(conn, session, "pointer")):
            state.add_event(conn, session, "expanded", rel)
    return 0


def revision(content: bytes | None) -> str | None:
    return hashlib.sha256(content).hexdigest() if content is not None else None


def cmd_read_file(args, conn) -> int:
    rel = vault_rel(args.path)
    if not rel.endswith(".md"):
        raise UsageError("只能读取记忆库里的 Markdown 文件")
    current = vault.file_bytes(rel)
    print(json.dumps({"path": rel, "text": current.decode("utf-8") if current is not None else None,
                      "revision": revision(current)}, ensure_ascii=False))
    return 0


# ---- save -------------------------------------------------------------------------


WRITABLE = (vault.STATE, vault.TODO)


def check_save(rel: str, conn, session: str, content: bytes | None) -> tuple[bytes | None, list[str]]:
    """Normalize the proposed edit without writing it and report anything that prevents saving."""
    project = vault.project_of(rel)
    if rel != vault.TABLE and (project is None or rel not in {project.rel(name) for name in WRITABLE}):
        return None, [f"{rel}：只能 save 项目表或某个项目（含无归属）的 现状.md、待办.md；新项目先在项目表加一行"]
    problems: list[str] = []
    head = vault.head_blob(rel)
    base = state.read_base(conn, session, rel) if session else head
    if head and base is None:
        problems.append(f"{rel}：本会话没读过这份文件，先运行 show 读取，确认改动基于最新内容后再 save")
    elif head and base != head:
        state.record_read(conn, session, rel, head)
        problems.append(
            f"{rel}：你读取之后它被别的会话改过（{vault.last_commit_of(rel)}）。用 show 重读，把对方的改动合进你的版本后再 save"
        )
    if content is None:
        return None, problems
    try:
        text = content.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return None, [*problems, f"{rel}：不是 UTF-8 文本"]
    if not text.endswith("\n"):
        text += "\n"
    if rel == vault.TABLE:
        issues = check_table(text)
        if not issues:
            text = keep_archived_directories(conn, text)
    else:
        if project and rel.endswith(vault.TODO):
            text = vault.stamp_todos(text, dt.date.today())
        elif project and rel.endswith(vault.STATE):
            committed = vault.git("cat-file", "blob", head) if head else ""
            text = vault.stamp_state(text, committed, dt.date.today())
        issues = vault.check_file(rel, text)
    problems.extend(f"{rel}：{issue}" for issue in issues)
    return text.encode("utf-8"), problems


def keep_archived_directories(conn, table: str) -> str:
    """The new project table with the directories its rows dropped kept while archived sessions lie in them."""
    raw.refresh(conn)
    cwds = [row["cwd"] for row in conn.execute("SELECT DISTINCT cwd FROM raw_files")]
    committed = vault.file_at("HEAD", vault.TABLE) or b""  # a host edits the working file before it saves
    table, kept = vault.keep_directories(committed.decode("utf-8"), table, cwds)
    for item in kept:
        print(f"保留旧目录 {item}：那里存档的会话仍归这个项目；要它们归入{vault.UNASSIGNED_NAME}，之后单独删掉这个目录")
    return table


def excluded_conflicts(directories: list[str], excluded_dirs: list[str]) -> list[str]:
    """Why any of these project directories collides with 排除目录.md."""
    return [
        f"目录「{path}」已被排除，先恢复记忆（memoryctl include）再加入项目"
        for path in directories
        if vault.WINDOWS_PATH_RE.fullmatch(path) and vault.excluded(path, excluded_dirs)
    ]


def check_table(text: str, excluded_dirs: list[str] | None = None) -> list[str]:
    """What add-project / update-project would refuse in the project table's rows."""
    problems: list[str] = []
    seen: set[str] = set()
    excluded = vault.excluded_directories() if excluded_dirs is None else excluded_dirs
    end, rows = vault.table_rows(text)
    for number, cells in rows:
        if len(cells) != 4:
            problems.append(f"第 {number} 行：项目表每行四列（项目名称 | project_id | 本机目录 | 职责）")
            continue
        _, issues = vault.table_row(*cells)
        if cells[1] in seen:
            issues.append(f"project_id {cells[1]} 重复")
        seen.add(cells[1])
        issues.extend(excluded_conflicts(vault.split_directories(cells[2]), excluded))
        problems.extend(f"第 {number} 行：{issue}" for issue in issues)
    if not end:
        problems.append("找不到项目表")
    return problems


def desktop_edits() -> dict[str, tuple[str | None, bytes]]:
    try:
        files = json.load(sys.stdin)
    except ValueError as exc:
        raise UsageError("要保存的文件格式无效") from exc
    if not isinstance(files, list) or not files:
        raise UsageError("没有要保存的文件")
    edits = {}
    for file in files:
        if not isinstance(file, dict) or not isinstance(file.get("path"), str) or not isinstance(file.get("text"), str) \
                or "revision" not in file or not isinstance(file["revision"], (str, type(None))):
            raise UsageError("要保存的文件缺少路径、正文或版本")
        rel = vault_rel(file["path"])
        if rel in edits:
            raise UsageError(f"{rel} 重复提交")
        edits[rel] = (file["revision"], file["text"].rstrip().encode("utf-8") + b"\n")
    return edits


def cmd_save(args, conn) -> int:
    session = state.session_key(args.actor)
    if args.actor != "human" and not session:
        # Saving as nobody would skip the conflict check and leave the write unrecorded.
        raise UsageError(f"认不出当前 {args.actor} 会话：环境变量 {config.HOSTS[args.actor].session_variable} 为空。"
                         "宿主可能改了会话变量，先查明再 save；人工保存去掉 --actor")
    if args.stdin_json and args.actor != "human":
        raise UsageError("桌面端保存只使用 human 身份")
    # Checked and committed under one lock, so two sessions saving one file cannot both pass the check.
    with save_lock():
        edits = desktop_edits() if args.stdin_json else {}
        rels = list(edits) if args.stdin_json else list(dict.fromkeys(vault_rel(item) for item in args.file))
        problems: list[str] = []
        updates = {}
        for rel in rels:
            current = vault.file_bytes(rel)
            proposed = current
            if args.stdin_json:
                expected, proposed = edits[rel]
                if revision(current) != expected:
                    raise vault.WriteConflict(f"{rel} 在打开后被改过，请刷新后再改")
            checked, issues = check_save(rel, conn, session, proposed)
            problems.extend(issues)
            updates[rel] = (current, checked)
        if problems:
            print("未提交：", *problems, sep="\n- ")
            return 1
        commit = vault.commit_edits(updates, f"memory: {args.actor} {state.short_id(session) or 'human'} save {', '.join(rels)}")
        for rel in rels:
            state.record_read(conn, session, rel, vault.head_blob(rel))
            if session:
                state.add_event(conn, session, "write", rel)
    print(f"已提交 {commit}" if commit else "没有改动，未提交")
    try:
        index.refresh(conn, budget_seconds=5)
    except (OSError, sqlite3.Error) as exc:
        print(f"索引待刷新：{exc}")
    report_history(rels)
    report_todos(rels)
    return 0


def report_history(rels: list[str]) -> None:
    """A reminder, not a refusal: a dated fact may well belong in a 现状."""
    for rel in rels:
        if rel.endswith(vault.STATE) and (numbers := vault.history_lines(vault.read(rel))):
            print(f"提醒 {rel}：第 {'、'.join(map(str, numbers))} 行像事情的经过。现状只写此刻成立的状态，经过和原因可从原始存档查到，能删就删")


def report_todos(rels: list[str]) -> None:
    """The 待办 due now of every project this save touched, for the session's final report."""
    today = dt.date.today()
    for rel in rels:
        project = vault.project_of(rel)
        if project is None or not rel.endswith(vault.TODO):
            continue
        todos, _ = vault.parse_todos(vault.read(rel))
        due = [todo.line for todo in todos if todo.due(today)]
        waiting = len(todos) - len(due)
        print(f"{project.name} 当前待办：", *(due or ["- 无"]), sep="\n")
        if waiting:
            print(f"（另有 {waiting} 条未到时机）")


# ---- retrieve / index / check / stats ---------------------------------------------------------


def excerpt(row) -> str:
    return " ".join(row["text"].split())[:240]


def archived_session(conn, suffix: str) -> str:
    matches = raw.matching_sessions(conn, suffix)
    if len(matches) != 1:
        raise UsageError(f"{suffix}：存档里有 {len(matches)} 个会话与它相符，要正好一个")
    return matches[0]


def cmd_retrieve(args, conn) -> int:
    raw.refresh(conn)
    index.refresh(conn, budget_seconds=10, raw=True)
    target = ""
    if args.session:
        target = archived_session(conn, args.session)
    window = index.time_window(args.query)
    narrowing = raw.Narrowing(host=args.host, skill=args.skill, file=args.file, model=args.model, nested=args.nested)
    chunks, semantic, reranked = raw.search(conn, args.query, project_id=args.project_id, session=target, limit=args.limit or 5,
                                            window=window, narrowing=narrowing)
    units: list = []
    if not target:
        units, unit_semantic = index.search(conn, args.query, project_id=args.project_id, limit=args.limit or (5 if args.json else 3))
        semantic = semantic or unit_semantic
    if session := state.session_key(args.actor):
        state.add_event(conn, session, "retrieve", args.query)
        if target and any(row["item"] == target for row in state.events(conn, session, "pointer")):
            state.add_event(conn, session, "expanded", target)
    if args.json:
        results = [
            {"kind": row["kind"], "title": row["title"], "path": row["rel_path"], "project_id": row["project_id"], "excerpt": excerpt(row)}
            for row in units
        ]
        found = [{"project_id": row["project_id"], "day": row["day"], "session": row["session"], "turn": row["turn"] + 1,
                  "text": row["text"], "header": raw.header(conn, row["session"])} for row in chunks]
        dates = [day.isoformat() for day in window] if window else None
        print(json.dumps({"semantic": semantic, "reranked": reranked, "dates": dates, "results": results, "chunks": found}, ensure_ascii=False))
        return 0
    if window:
        print(f"（存档只看 {window[0]} 至 {window[1]}）")
    if not semantic:
        print("（本次只按关键词排序：向量模型没调通）")
    if chunks and not reranked and models.provider("rerank") != "off":
        print(f"（本次存档片段没有重排：重排模型{state.get_setting(conn, 'rerank:error') or '没调通'}）")
    for row in chunks:
        about = raw.header(conn, row["session"])
        print(f"- [{row['day']} {row['project_id']} {state.short_id(row['session'])} 第 {row['turn'] + 1} 轮]"
              + (f"\n  {about}" if about else "") + f"\n{row['text']}\n")
    if chunks:
        print("（看命中处前后几轮：memoryctl show-session <会话末 8 位> --turn <轮次>）")
    for row in units:
        if row["kind"] == "待办":  # its text is the whole line, its title that line without the condition
            print(f"- [待办] {row['text'].removeprefix('- ')}  ({row['rel_path']})")
        else:
            print(f"- [{row['kind']}] {row['title']}  ({row['rel_path']})\n  {excerpt(row)}")
    if not chunks and not units:
        print("没有结果")
    return 0


def cmd_index(args, conn) -> int:
    raw.refresh(conn)
    print(f"units={index.scan(conn)} vectors={index.sync_vectors(conn, None, raw=True)}")
    return 0


def check_vault() -> tuple[list[str], list[str]]:
    """Check the Vault and return its problems and listed exclusions."""
    table = vault.read(vault.TABLE)
    excluded_text = vault.read(vault.EXCLUDED)
    excluded = vault.excluded_directories(excluded_text)
    problems = [f"{vault.TABLE}：{issue}" for issue in check_table(table, excluded)]
    problems.extend(f"{vault.EXCLUDED}：{issue}" for issue in vault.check_excluded(excluded_text))
    root = vault.root()
    projects = vault.all_projects(table)
    known = {project.rel_dir for project in projects}
    for directory in (root / vault.PROJECTS).iterdir():
        if directory.is_dir() and f"{vault.PROJECTS}/{directory.name}" not in known:
            problems.append(f"{vault.PROJECTS}/{directory.name}：项目表里没有这个 project_id")
    for project in projects:
        for name in WRITABLE:
            rel = project.rel(name)
            if (root / rel).is_file():
                problems.extend(f"{rel}：{issue}" for issue in vault.check_file(rel, vault.read(rel)))
        for path in (root / project.rel_dir).glob("*"):
            if path.name not in WRITABLE:
                problems.append(f"{vault.rel(path)}：不属于记忆库结构")
    problems.extend(f"{path}：改动还没提交" for path in vault.uncommitted_paths())
    return problems, excluded


def cmd_check(args, conn) -> int:
    problems, _ = check_vault()
    print("\n".join(problems) or "ok")
    return 1 if problems else 0


def cmd_archive_integrity(args, conn) -> int:
    print(json.dumps(raw.integrity(conn), ensure_ascii=False))
    return 0


def cmd_system(args, conn) -> int:
    problems, excluded = check_vault()
    print(json.dumps({"check": {"ok": not problems, "output": "\n".join(problems) or "ok"},
                      "excluded": excluded,
                      "state_root": str(config.state_root().resolve()),
                      **sync.status(conn)}, ensure_ascii=False))
    return 0


STATS_WEEKS = 8


def cmd_stats(args, conn) -> int:
    """Totals, then per week whether memory earned its keep: the share of that week's sessions that wrote or
    retrieved, how many pointers were opened, and how many nudges were followed by a write within 15 minutes."""
    totals = dict(conn.execute("SELECT kind, COUNT(*) FROM events GROUP BY kind"))
    for kind in ("pointer", "expanded", "retrieve", "topic", "write", "nudge"):
        print(f"{kind}={totals.get(kind, 0)}")
    week = "date(substr({0}, 1, 10), '-6 days', 'weekday 1')"  # the Monday of that week
    rows = conn.execute(f"""
        WITH started AS (SELECT session, {week.format('started_at')} AS week FROM sessions),
             session_counts AS (
                 SELECT s.week, COUNT(*) AS sessions,
                        COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM events e WHERE e.session=s.session AND e.kind='write')) AS writers,
                        COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM events e WHERE e.session=s.session AND e.kind='retrieve')) AS retrievers
                 FROM started s GROUP BY s.week
             ), event_counts AS (
                 SELECT {week.format('n.at')} AS week,
                        COUNT(*) FILTER (WHERE n.kind='pointer') AS pointers,
                        COUNT(*) FILTER (WHERE n.kind='expanded') AS expanded,
                        COUNT(*) FILTER (WHERE n.kind='nudge') AS nudges,
                        COUNT(*) FILTER (WHERE n.kind='nudge' AND EXISTS (
                            SELECT 1 FROM events w WHERE w.session=n.session AND w.kind='write'
                            AND w.at > n.at AND julianday(w.at) - julianday(n.at) <= 15.0 / 1440)) AS answered
                 FROM events n WHERE n.kind IN ('pointer', 'expanded', 'nudge') GROUP BY 1
             )
        SELECT s.*, e.pointers, e.expanded, e.nudges, e.answered
        FROM session_counts s LEFT JOIN event_counts e ON e.week=s.week ORDER BY s.week DESC LIMIT ?""", (STATS_WEEKS,)).fetchall()
    if rows:
        print("\n周一起        会话  写记忆  检索   指针 展开  提醒 之后写了")
    for row in rows:
        writers = f"{row['writers'] * 100 // row['sessions']}%"
        retrievers = f"{row['retrievers'] * 100 // row['sessions']}%"
        print(f"{row['week']}  {row['sessions']:>5}  {writers:>5}  {retrievers:>4}"
              f"  {row['pointers'] or 0:>5} {row['expanded'] or 0:>4}  {row['nudges'] or 0:>4} {row['answered'] or 0:>4}")
    return 0


def health(conn, since: str, project_id: str) -> dict:
    """Whether memory earned its keep among the sessions opened since then: how many wrote or retrieved, how many
    pointers were shown and opened, how many nudges a write followed within 15 minutes."""
    row = conn.execute("""
        WITH opened AS (SELECT session FROM sessions WHERE started_at >= ? AND (? = '' OR project_id = ?))
        SELECT COUNT(*) AS sessions,
               COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM events e WHERE e.session=o.session AND e.kind='write')) AS wrote,
               COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM events e WHERE e.session=o.session AND e.kind='retrieve')) AS retrieved,
               (SELECT COUNT(*) FROM events e JOIN opened p ON p.session=e.session WHERE e.kind='pointer') AS pointers,
               (SELECT COUNT(*) FROM events e JOIN opened p ON p.session=e.session WHERE e.kind='expanded') AS expanded,
               (SELECT COUNT(*) FROM events e JOIN opened p ON p.session=e.session WHERE e.kind='nudge') AS nudges,
               (SELECT COUNT(*) FROM events n JOIN opened p ON p.session=n.session WHERE n.kind='nudge' AND EXISTS (
                    SELECT 1 FROM events w WHERE w.session=n.session AND w.kind='write'
                    AND w.at > n.at AND julianday(w.at) - julianday(n.at) <= 15.0 / 1440)) AS answered
        FROM opened o""", (since, project_id, project_id)).fetchone()
    return dict(row)


def cmd_insights(args, conn) -> int:
    """What the sessions of the last --days days (all with 0) used, and how memory served them, as JSON."""
    raw.refresh(conn)
    since = dt.datetime.now(dt.UTC) - dt.timedelta(days=args.days) if args.days else None
    found = raw.insights(conn, since, args.project_id)
    found["health"] = health(conn, since.isoformat(timespec="seconds") if since else "", args.project_id)
    print(json.dumps(found, ensure_ascii=False))
    return 0


def safe_state_bytes(path) -> int | None:
    if not path.is_file():
        return None
    raw_bytes = path.read_bytes()
    try:
        return vault.state_bytes(raw_bytes.decode("utf-8"))
    except UnicodeDecodeError:
        return len(raw_bytes)


def cmd_overview(args, conn) -> int:
    raw.refresh(conn)
    archived = raw.listing(conn)
    today = dt.date.today()
    root = vault.root()
    projects = []
    for project in vault.all_projects():
        number = state.session_count(conn, project.project_id)
        todos, errors = vault.parse_todos(vault.read(project.rel(vault.TODO)))
        state_path = root / project.rel(vault.STATE)
        projects.append({
            "id": project.project_id,
            "name": project.name,
            "dir": project.rel_dir,
            "directories": list(project.paths),
            "summary": project.summary,
            "sessions": number,
            "state_bytes": safe_state_bytes(state_path),
            "todos": [{"line": todo.line, "kind": todo.kind, "value": todo.value, "text": todo.text, "due": todo.due(today)} for todo in todos],
            "todo_errors": errors,
            "archived": archived.get(project.project_id, []),
        })
    print(json.dumps({"today": today.isoformat(), "state_max_bytes": vault.STATE_MAX_BYTES, "projects": projects}, ensure_ascii=False))
    return 0


def cmd_show_session(args, conn) -> int:
    """The archived session as JSON for the desktop; with --turn, those turns as text for a model reading on from a hit."""
    raw.refresh(conn)
    session = archived_session(conn, args.session)
    entries = raw.read_archive(raw.archive_path(session))[1]
    if args.turn is None:
        print(json.dumps({"session": session, **raw.described(conn, session), "entries": entries}, ensure_ascii=False))
        return 0
    turns = sources.group_turns(entries)
    first, last = max(args.turn - 1 - args.around, 0), min(args.turn - 1 + args.around, len(turns) - 1)
    if first > last:
        raise UsageError(f"{session} 只有 {len(turns)} 轮")
    if about := raw.header(conn, session):
        print(about)
    for number in range(first, last + 1):
        print(f"\n## 第 {number + 1} 轮")
        for entry in turns[number]:
            print(f"{entry['kind']}：{entry['text']}")
    return 0


def cmd_delete_archive(args, conn) -> int:
    raw.refresh(conn)
    session = archived_session(conn, args.session)
    raw.delete_session(conn, session)
    print(f"已把 {session} 移出原始存档；原文件进了回收站，这个会话再有新内容时会重新存档")
    return 0


def archive_this_session(conn, actor: str) -> str:
    """Archive the session this command runs in now, rather than at the next scheduled run; its archive key."""
    key = state.session_key(actor)
    if not key or (transcript := next((item for item in sources.find_transcripts() if item.key == key), None)) is None:
        raise UsageError("认不出本会话的转录，用 --session 指定会话")
    if errors := raw.archive(conn, [transcript])[1]:
        raise UsageError(f"本会话没能存档：{errors[0]}")
    raw.refresh(conn)
    archive_key = transcript.archive_key
    if not raw.archive_path(archive_key).is_file():
        raise UsageError("本会话还没能存档（宿主还没写好它的转录），稍后再试")
    return archive_key


def cmd_move_session(args, conn) -> int:
    project = vault.project(args.project_id) if args.project_id else None
    if project is None:
        raise UsageError(f"项目表里没有 {args.project_id}")
    if args.session:
        raw.refresh(conn)
        session = archived_session(conn, args.session)
    else:
        session = archive_this_session(conn, args.actor)
    raw.assign(conn, session, project.project_id)
    print(f"已把 {session} 归到 {project.name}")
    return 0


# ---- project table ----------------------------------------------------------------


def write_table_row(args, conn, *, adding: bool) -> int:
    row, problems = vault.table_row(args.name, args.project_id, args.dirs, args.summary)
    problems.extend(excluded_conflicts(vault.split_directories(args.dirs), vault.excluded_directories()))
    original = vault.file_bytes(vault.TABLE)
    table = original.decode("utf-8") if original is not None else ""
    lines = table.rstrip("\n").splitlines()
    end, rows = vault.table_rows(table)
    current = next((number - 1 for number, cells in rows if cells[1:2] == [args.project_id]), None)
    if adding and current is not None:
        problems.append(f"项目表里已经有 {args.project_id}")
    if not adding and current is None:
        problems.append(f"项目表里没有 {args.project_id}")
    if not end:
        problems.append(f"{vault.TABLE} 里找不到项目表")
    if problems:
        print("未提交：", *problems, sep="\n- ")
        return 1
    updates: dict[str, tuple[bytes | None, bytes | None]] = {}
    if current is None:
        lines.insert(end, row)
        project = vault.Project(args.name.strip(), args.project_id)
        for name, kind in ((vault.STATE, "现状"), (vault.TODO, "待办")):
            rel = project.rel(name)
            existing = vault.file_bytes(rel)
            updates[rel] = (existing, existing if existing is not None else f"# {project.name}：{kind}\n".encode())
    else:
        lines[current] = row
    updates[vault.TABLE] = (original, keep_archived_directories(conn, "\n".join(lines) + "\n").encode())
    commit = vault.commit_edits(updates, f"memory: {args.actor} {'add' if adding else 'update'} project {args.project_id}")
    raw.refresh(conn)
    index.refresh(conn, budget_seconds=5)
    print(f"已{'新建' if adding else '更新'} {args.name.strip()}，提交 {commit}")
    return 0


def cmd_add_project(args, conn) -> int:
    with save_lock():
        return write_table_row(args, conn, adding=True)


def cmd_update_project(args, conn) -> int:
    with save_lock():
        return write_table_row(args, conn, adding=False)


# ---- exclude / include ----------------------------------------------------------------


def write_excluded(args, conn, *, excluding: bool) -> int:
    shown = vault.clean_directory(args.directory)
    directory = vault.normalize_directory(shown)
    listed = vault.excluded_directories()
    kept = [item for item in listed if vault.normalize_directory(item) != directory]
    problems = []
    if excluding:
        if not vault.WINDOWS_PATH_RE.fullmatch(shown):
            problems.append("要写本机绝对路径（如 D:\\项目），不能含「|」「;」「；」或换行")
        if len(kept) < len(listed):
            problems.append("已经在排除目录里")
        else:
            problems.extend(f"已被排除目录「{item}」覆盖，无需重复添加"
                            for item in kept if vault.contains(vault.normalize_directory(item), directory))
        problems.extend(f"它包含项目「{row.name}」的目录，先 remove-project {row.project_id}"
                        for row in vault.projects() if any(vault.contains(directory, item) for item in row.directories))
    elif len(kept) == len(listed):
        problems.append("不在排除目录里")
    commit = ""
    if not problems:
        items = [*kept, shown] if excluding else kept
        text = vault.EXCLUDED_HEADER + "".join(f"\n- {item}" for item in items) + ("\n" if items else "")
        action = "exclude" if excluding else "include"
        commit = vault.commit_edits({vault.EXCLUDED: (vault.file_bytes(vault.EXCLUDED), text.encode("utf-8"))},
                                    f"memory: {args.actor} {action} {shown}")
    if excluding and (not problems or len(kept) < len(listed)):
        try:
            raw.refresh(conn)  # also finishes an earlier exclusion if its archive cleanup failed
        except OSError as exc:
            if not problems:
                raise RuntimeError(f"已写入 {vault.EXCLUDED}（提交 {commit}），但清理已有存档失败：{exc}") from exc
            raise
    if problems:
        print("未提交：", *problems, sep="\n- ")
        return 1
    print(f"已{'排除' if excluding else '恢复'} {shown}，提交 {commit}")
    return 0


def cmd_exclude(args, conn) -> int:
    with save_lock():
        return write_excluded(args, conn, excluding=True)


def cmd_include(args, conn) -> int:
    with save_lock():
        return write_excluded(args, conn, excluding=False)


# ---- remove-project ----------------------------------------------------------------


def cmd_remove_project(args, conn) -> int:
    project = vault.project(args.project_id)
    if project is None or project.project_id == vault.UNASSIGNED_ID:
        print(f"项目表里没有 {args.project_id}")
        return 1
    with save_lock():
        if drafts := vault.edited_paths(project.rel_dir):
            print(f"{project.name} 有没提交的改动（{'、'.join(drafts)}）：先 save 或还原，再移除")
            return 1
        # Its files leave in one commit that is undone whole if it fails, and stay in the Vault's Git history.
        original = vault.file_bytes(vault.TABLE)
        table = original.decode("utf-8") if original is not None else ""
        removed = {number for number, cells in vault.table_rows(table)[1] if cells[1:2] == [project.project_id]}
        kept = [line for number, line in enumerate(table.splitlines(), 1) if number not in removed]
        updates = {rel: (vault.file_bytes(rel), None) for rel in vault.git("ls-files", "--", project.rel_dir).splitlines() if rel}
        updates[vault.TABLE] = (original, ("\n".join(kept) + "\n").encode("utf-8"))
        commit = vault.commit_edits(updates, f"memory: {args.actor} remove project {project.project_id}")
        directory = vault.root() / project.rel_dir
        if any(path.is_file() for path in directory.rglob("*")):  # untracked leftovers
            vault.to_recycle_bin(directory)
        elif directory.exists():
            shutil.rmtree(directory)
    index.refresh(conn, budget_seconds=5)
    print(f"已移除 {project.name}，它的存档归入{vault.UNASSIGNED_NAME}，提交 {commit}")
    return 0


# ---- rollback / backup / sync ----------------------------------------------------------------

SAVE_COMMIT_RE = re.compile(r"^memory:\s+(\S+)\s+(\S+)\s+save\b")
ROLLBACK_COMMIT_RE = re.compile(r"^memory:\s+\S+\s+rollback\b")


def commit_source(subject: str) -> tuple[str, str]:
    match = SAVE_COMMIT_RE.match(subject)
    return (match.group(1), match.group(2)) if match else ("manual", "")


def find_session_by_short(conn, actor: str, short_id: str) -> str:
    """Resolve a commit's short session id without choosing between ambiguous matches."""
    pattern = f"{actor}:%{short_id}"
    queries = (
        ("SELECT session FROM sessions WHERE session LIKE ?", (pattern,)),
        ("SELECT session FROM raw_files WHERE session LIKE ?", (pattern,)),
        ("SELECT session FROM archive_sources WHERE session LIKE ?", (pattern,)),
    )
    found = {row["session"] for sql, params in queries for row in conn.execute(sql, params)
             if state.short_id(row["session"]) == short_id}
    if len(found) > 1:
        raise UsageError(f"会话编号 {short_id} 对应多个会话，无法安全回滚")
    return next(iter(found), "")


def rollback_plan(conn, project_id: str) -> dict:
    """Describe what rolling back this project's latest 现状/待办 change would restore and forget."""
    project = vault.project(project_id)
    if project is None:
        raise UsageError(f"项目表里没有 {project_id}")
    targets = [project.rel(vault.STATE), project.rel(vault.TODO)]
    recent = vault.commits_of(*targets, limit=1)
    base = {"project_id": project.project_id, "project_name": project.name, "can_rollback": False, "reason": "", "token": "",
            "actor": "", "short_id": "", "committed_at": "", "files": [], "session": None}
    if vault.git("status", "--porcelain", "--untracked-files=all", "--", *targets).strip():
        return {**base, "reason": "现状或待办有未提交的改动，请先处理它们"}
    if not recent:
        return {**base, "reason": "这个项目还没有可回滚的改动"}
    head_hash, head_epoch, head_subject = recent[0]
    committed_at = dt.datetime.fromtimestamp(head_epoch).astimezone().isoformat(timespec="seconds")
    if ROLLBACK_COMMIT_RE.match(head_subject):
        return {**base, "committed_at": committed_at, "reason": "最近一次操作已是回滚"}
    actor, short_id = commit_source(head_subject)
    is_host_session = actor not in ("human", "manual") and bool(short_id)
    files: list[dict] = []
    for rel in targets:
        history = vault.commits_of(rel, limit=None if is_host_session else 2)
        if not history:
            continue
        if is_host_session:
            if commit_source(history[0][2]) != (actor, short_id):
                continue
            target_commit = next((h for h, _, subj in history if commit_source(subj) != (actor, short_id)), "")
        else:
            if history[0][0] != head_hash:
                continue
            target_commit = history[1][0] if len(history) > 1 else ""
        current = vault.file_bytes(rel)
        before = vault.file_at(target_commit, rel) if target_commit else None
        if before == current:
            continue
        files.append({"path": rel, "before": before.decode("utf-8") if before is not None else None,
                      "after": current.decode("utf-8") if current is not None else None})
    if not files:
        return {**base, "actor": actor, "short_id": short_id, "committed_at": committed_at,
                "reason": "没有需要恢复的现状或待办改动"}
    session_info = None
    if is_host_session:
        raw.refresh(conn)
        full_session = find_session_by_short(conn, actor, short_id)
        row = conn.execute("SELECT title, started, last_active, turns FROM raw_files WHERE session=?", (full_session,)).fetchone() if full_session else None
        session_info = {
            "session": full_session,
            "host": actor,
            "short_id": short_id,
            "archived": bool(row),
            "title": str(row["title"]) if row else "",
            "started": raw.local_time(row["started"]) if row else "",
            "last_active": raw.local_time(row["last_active"]) if row else "",
            "turns": int(row["turns"]) if row else 0,
        }
    token = revision(json.dumps([head_hash, files, session_info], ensure_ascii=False, sort_keys=True).encode("utf-8"))
    return {**base, "can_rollback": True, "token": token, "actor": actor, "short_id": short_id,
            "committed_at": committed_at, "files": files, "session": session_info}


def report_rollback_preview(plan: dict, json_output: bool) -> None:
    if json_output:
        print(json.dumps(plan, ensure_ascii=False))
    elif not plan["can_rollback"]:
        print(plan["reason"])
    else:
        names = "、".join(item["path"] for item in plan["files"])
        extra = f"，并抹掉会话 {plan['session']['session'] or plan['short_id']}" if plan["session"] else ""
        print(f"将恢复 {names}{extra}")


def cmd_rollback(args, conn) -> int:
    with save_lock():
        plan = rollback_plan(conn, args.project_id)
        if args.dry_run:
            report_rollback_preview(plan, args.json)
            return 0
        if args.expect is not None and args.expect != plan["token"]:
            raise vault.WriteConflict("回滚预览已过期，请重新打开预览")
        if not plan["can_rollback"]:
            raise UsageError(plan["reason"])
        updates: dict[str, tuple[bytes | None, bytes | None]] = {}
        for item in plan["files"]:
            after, before = (item[key].encode("utf-8") if item[key] is not None else None for key in ("after", "before"))
            updates[item["path"]] = (after, before)
        label = f"{plan['actor']} {plan['short_id']}".strip() if plan["short_id"] else plan["actor"]
        commit = vault.commit_edits(updates, f"memory: {args.actor} rollback {plan['project_id']} ({label})")
        forgotten = plan["session"]["session"] if plan["session"] else ""
        if forgotten:
            try:
                raw.delete_session(conn, forgotten)
            except (OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
                raise RuntimeError(f"文件已回滚（{commit}），会话 {forgotten} 的存档清理失败：{exc}") from exc
    index.refresh(conn, budget_seconds=5)
    result = {"commit": commit, "files": [item["path"] for item in plan["files"]], "forgotten_session": forgotten}
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        tail = f"，已抹掉会话 {forgotten}" if forgotten else ""
        print(f"已回滚 {', '.join(result['files'])}（提交 {commit}）{tail}")
    return 0


def cmd_backup(args, conn) -> int:
    print(f"已备份到 {sync.backup(conn)}")
    return 0


def cmd_sync(args, conn) -> int:
    # Local models cost no money, only time on this machine: a round may catch up on a long backlog.
    report = sync.run(vector_budget=5.0 if args.quick else 600.0 if models.provider("embedding") == "local" else 60.0)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        for key, value in report.items():
            print(f"{key}={value}")
    return 0


def setup_home(args) -> Path:
    if args.home:
        return Path(args.home)
    installed = config.RUNTIME_ROOT / "hosts"
    return config.RUNTIME_ROOT if installed.is_dir() else setup.default_home()


def cmd_setup(args) -> int:
    hosts = [host for host in args.hosts.split(",") if host] if args.hosts is not None else None
    report = setup.setup(setup_home(args), vault=Path(args.vault) if args.vault else None, hosts=hosts,
                         task=not args.no_task, verify=args.verify)
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False))
    else:
        print(f"Runtime：{report.home}\n记忆库：{report.vault}\n已接入：{'、'.join(config.HOSTS[h].name for h in report.hosts) or '无'}")
        print(("不一致：" if args.verify else "改动：") + ("、".join(report.changed) or "无"))
        for warning in report.warnings:
            print(f"注意：{warning}")
    return 1 if args.verify and report.changed else 0


def cmd_setup_info(args) -> int:
    """What the first-run wizard needs before anything is installed."""
    home = setup_home(args)
    configured = home / config.CONFIG_PATH
    installed = configured.is_file()
    vault_root, hosts = "", []
    if installed:
        config.use(configured)
        vault_root, hosts = str(config.vault_root()), config.hosts()
    print(json.dumps({"home": str(home), "installed": installed, "vault": vault_root, "hosts": hosts,
                      "suggested_vault": str(Path.home() / "Documents" / "记忆库"), "available": setup.available_hosts(),
                      "host_names": {key: host.name for key, host in config.HOSTS.items()}}, ensure_ascii=False))
    return 0


def cmd_doctor(args, conn) -> int:
    """Whether the installation matches its payload, the Vault checks out, and archiving, hooks and pointers work."""
    problems = []
    report = setup.setup(config.home(), verify=True)
    if report.changed:
        problems.append(f"安装和程序自带的不一致：{'、'.join(report.changed)}；点「修复安装」或运行 memoryctl setup")
    vault_issues, _ = check_vault()
    problems.extend(vault_issues)
    latest = sync.status(conn).get("latest") or {}
    if latest.get("archive_errors"):
        problems.append(f"最近一轮存档出错：{'；'.join(latest['archive_errors'])[:300]}")
    journal = config.state_root() / "logs" / "hooks.jsonl"
    lines = journal.read_text(encoding="utf-8", errors="replace").splitlines()[-2000:] if journal.is_file() else []
    recent = list(state.json_lines(lines))
    errors = [entry for entry in recent[-200:] if "error" in entry]
    if errors:
        problems.append(f"Hook 最近出错：{str(errors[-1]['error'])[:300]}")
    lookups = [entry for entry in recent if entry.get("event") == "prompt-submit" and "pointers" in entry]
    last = lookups[-100:]
    unavailable = sum(entry["pointers"] == "unavailable" for entry in last)
    if len(last) >= 20 and unavailable * 2 > len(last):
        problems.append(f"最近 {len(last)} 次查指针有 {unavailable} 次向量模型调不通")
    scored = [entry for entry in lookups if entry.get("best") is not None][-100:]
    if len(scored) >= 100 and not any(isinstance(entry["pointers"], int) and entry["pointers"] > 0 for entry in scored):
        problems.append("最近 100 条提问都没得到指针，门槛可能太高：在检索设置里点「校准」")
    if args.json:
        print(json.dumps({"ok": not problems, "problems": problems}, ensure_ascii=False))
    else:
        print("\n".join(problems) or "ok")
    return 1 if problems else 0


def cmd_models(args, conn) -> int:
    if args.action == "download":
        model = local.CATALOG.get(args.model or "")
        if not model:
            raise UsageError(f"没有这个模型：{args.model}；可选 {'、'.join(local.CATALOG)}")
        local.download(model, lambda done, total: print(json.dumps({"done": done, "total": total}), flush=True))
    elif args.action == "probe":
        print(json.dumps(local.probe(), ensure_ascii=False))
    elif args.action == "warm":
        with contextlib.suppress(models.ModelUnavailable):
            models.embed(["预热"], timeout=local.START_SECONDS)
    elif args.action == "stop":
        local.stop()
    return 0


def cmd_retrieval(args, conn) -> int:
    if args.action == "set":
        try:
            result = models.configure(json.loads(sys.stdin.read()))
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
    elif args.action == "calibrate":
        try:
            found = index.calibrate(conn)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
        config.update({"pointers": {key: found[key] for key in ("threshold", "topic_similarity") if key in found}})
        result = {**models.settings(), "calibrated": found}
    else:
        result = models.settings()
    print(json.dumps(result, ensure_ascii=False))
    return 0


SETUP_COMMANDS = ("setup", "setup-info")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if reconfigure := getattr(stream, "reconfigure", None):
            with contextlib.suppress(ValueError):
                reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--actor", choices=(*config.HOSTS, "human"), default="human")
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show")
    show.add_argument("target")
    commands.add_parser("read-file").add_argument("path")
    save = commands.add_parser("save")
    save_input = save.add_mutually_exclusive_group(required=True)
    save_input.add_argument("--file", action="append")
    save_input.add_argument("--stdin-json", action="store_true")
    retrieve = commands.add_parser("retrieve")
    retrieve.add_argument("query")
    retrieve.add_argument("--project-id", default="")
    retrieve.add_argument("--limit", type=int)
    retrieve.add_argument("--json", action="store_true")
    retrieve.add_argument("--session", default="")
    for name in ("host", "skill", "file", "model"):
        retrieve.add_argument(f"--{name}", default="")
    retrieve.add_argument("--nested", action="store_true")
    commands.add_parser("overview")
    show_session = commands.add_parser("show-session")
    show_session.add_argument("session")
    show_session.add_argument("--turn", type=int)
    show_session.add_argument("--around", type=int, default=1)
    commands.add_parser("delete-archive").add_argument("session")
    move = commands.add_parser("move-session")
    move.add_argument("project_id")
    move.add_argument("--session", default="")
    for name in ("add-project", "update-project"):
        row = commands.add_parser(name)
        row.add_argument("project_id")
        row.add_argument("--name", required=True)
        row.add_argument("--dir", dest="dirs", action="append", required=True)
        row.add_argument("--summary", default="")
    remove = commands.add_parser("remove-project")
    remove.add_argument("project_id")
    for name in ("exclude", "include"):
        commands.add_parser(name).add_argument("directory")
    rollback = commands.add_parser("rollback")
    rollback.add_argument("project_id")
    rollback.add_argument("--dry-run", action="store_true")
    rollback.add_argument("--expect", help="require the revision token from the preview")
    rollback.add_argument("--json", action="store_true")
    sync_command = commands.add_parser("sync")
    sync_command.add_argument("--quick", action="store_true")
    sync_command.add_argument("--json", action="store_true")
    commands.add_parser("backup")
    commands.add_parser("index")
    commands.add_parser("check")
    commands.add_parser("system")
    commands.add_parser("archive-integrity")
    commands.add_parser("stats")
    insights = commands.add_parser("insights")
    insights.add_argument("--days", type=int, default=0)
    insights.add_argument("--project-id", default="")
    for name in SETUP_COMMANDS:
        installer = commands.add_parser(name)
        installer.add_argument("--home", default="")
        if name == "setup":
            installer.add_argument("--vault", default="")
            installer.add_argument("--hosts", help="comma-separated: claude,codex,antigravity,dsh")
            installer.add_argument("--no-task", action="store_true")
            installer.add_argument("--verify", action="store_true")
            installer.add_argument("--json", action="store_true")
    commands.add_parser("doctor").add_argument("--json", action="store_true")
    model_command = commands.add_parser("models")
    model_command.add_argument("action", choices=("download", "probe", "warm", "stop"))
    model_command.add_argument("model", nargs="?")
    commands.add_parser("retrieval").add_argument("action", nargs="?", choices=("show", "set", "calibrate"), default="show")
    args = parser.parse_args(argv)
    handler = globals()[f"cmd_{args.command.replace('-', '_')}"]
    if args.command in SETUP_COMMANDS:  # they run before a config exists
        try:
            return handler(args)
        except (OSError, RuntimeError, ValueError) as exc:
            print(exc, file=sys.stderr)
            return 2
    if not config.exists():
        print(f"记忆系统还没装好：缺少 {config.config_file()}；打开记忆统筹走一遍设置，或运行 memoryctl setup", file=sys.stderr)
        return 2
    with contextlib.closing(state.connect()) as conn:
        if any(state.is_incognito(conn, state.session_key(actor)) for actor in config.HOSTS):
            print("本会话是无痕会话，不使用记忆。", file=sys.stderr)
            return 2
        try:
            return handler(args, conn)
        except vault.WriteConflict as exc:
            print(exc, file=sys.stderr)
            return 3
        except (UsageError, OSError, RuntimeError) as exc:
            print(exc, file=sys.stderr)
            return 2


if __name__ == "__main__":
    raise SystemExit(main())

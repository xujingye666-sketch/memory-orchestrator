"""The scheduled run: copy changed host sessions to the raw archive, embed what is new, report what is wrong.

The scheduled task AgentMemorySync runs `memoryctl sync` every 15 minutes and keeps its
journal in logs/sync.jsonl; 记忆统筹 runs `sync --quick` for a sync on demand.
"""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import tempfile
import time
import traceback
import zipfile
from collections import deque
from pathlib import Path

import memory_config as config
import memory_dsh as dsh
import memory_index as index
import memory_models as models
import memory_raw as raw
import memory_state as state
import memory_transcripts as sources
import memory_vault as vault


HOST_NAMES = {"claude": "Claude Code", "codex": "Codex", "dsh": "DeepSeek Harness", "antigravity": "Antigravity"}
# Runs in a row (15 minutes apart) the embedding API may fail before the opening brief says so.
ALERT_ROUNDS = 4
# Searches in a row the rerank API may fail before the opening brief says so.
RERANK_ALERT_SEARCHES = 3
# How long a host may write transcripts with no memory hook running before the brief says so,
# judged on this much of the end of the hook journal.
HOOK_SILENCE_HOURS = 6
JOURNAL_TAIL_BYTES = 512 << 10
BACKUP_NAME = "agent-memory-backup.zip"
BACKUP_HOURS = 20  # about once a day, at the first run after that
BACKUP_ALERT_HOURS = 48


def backup(conn: sqlite3.Connection) -> Path:
    """Replace the one package in backup_root with a fresh one; its path.

    The package holds vault.bundle (the Vault's Git history: restore with `git clone vault.bundle`),
    archive/ as it is under the state root and a consistent copy of state.sqlite.  The config,
    which holds the API keys, stays out.  It is written beside the old one and swapped in
    whole, so a failed run leaves the last good package.
    """
    target = config.backup_root()
    if target is None:
        raise RuntimeError("配置里没有 backup_root")
    target.mkdir(parents=True, exist_ok=True)
    final = target / BACKUP_NAME
    with tempfile.TemporaryDirectory() as scratch, \
            tempfile.NamedTemporaryFile(dir=target, prefix=f"{BACKUP_NAME}.", suffix=".tmp", delete_on_close=False) as package:
        bundle = Path(scratch) / "vault.bundle"
        vault.git("bundle", "create", str(bundle), "--all")
        snapshot = Path(scratch) / "state.sqlite"
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as packed:
            packed.write(bundle, bundle.name)
            with raw.archive_lock():  # the state and the archive files from one moment
                with contextlib.closing(sqlite3.connect(snapshot)) as backup_conn:
                    conn.backup(backup_conn)
                packed.write(snapshot, snapshot.name)
                state_root = raw.archive_root().parent
                for path in sorted(raw.archive_paths()):
                    packed.write(path, path.relative_to(state_root).as_posix())
        package.close()
        os.replace(package.name, final)
    state.set_setting(conn, "backup:last", str(time.time()))
    state.set_setting(conn, "backup:error", "")
    return final


def backup_if_due(conn: sqlite3.Connection) -> str:
    """Back up when backup_root is set and the last good package is old enough: 'ok', 'failed' or '' for not due."""
    target = config.backup_root()
    if target is None or ((target / BACKUP_NAME).is_file()
                          and time.time() - float(state.get_setting(conn, "backup:last") or 0) < BACKUP_HOURS * 3600):
        return ""
    try:
        backup(conn)
    except (OSError, RuntimeError, sqlite3.Error, zipfile.BadZipFile) as exc:
        state.set_setting(conn, "backup:error", f"{type(exc).__name__}: {exc}"[:300])
        return "failed"
    return "ok"


def last_hook_times(journal: Path) -> dict[str, float]:
    """When each host's hooks last ran, from the end of the hook journal; a host absent there ran none lately."""
    try:
        with journal.open("rb") as handle:
            handle.seek(max(handle.seek(0, os.SEEK_END) - JOURNAL_TAIL_BYTES, 0))
            lines = handle.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    last: dict[str, float] = {}
    for record in state.json_lines(lines):
        if when := state.parse_time(str(record.get("time") or "")):
            last[str(record.get("actor"))] = when.timestamp()  # later lines win
    return last


def dsh_versions(conn) -> tuple[str, str]:
    """The installed DSH and its hook bridge; the DSH version is reread only when its app.asar changes."""
    asar = config.dsh_app() / "resources" / "app.asar"
    try:
        stamp = [asar.stat().st_mtime, asar.stat().st_size]
    except OSError:
        return "", dsh.bridge_version()
    cached = json.loads(state.get_setting(conn, "dsh:installed") or "{}")
    if cached.get("stamp") != stamp:
        cached = {"stamp": stamp, "version": dsh.installed_version()}
        state.set_setting(conn, "dsh:installed", json.dumps(cached))
    return cached["version"], dsh.bridge_version()


def record_health(conn, transcripts: list[sources.Transcript], report: dict) -> None:
    """Keep in setting `alerts` what the opening brief warns about: the embedding API failing run after run or the
    rerank API search after search, each with what went wrong, sessions
    that could not be archived, hooks gone silent while their host goes on, a backup failing for days, Vault changes
    left uncommitted, the DSH bridge left behind by a DSH update."""
    now = time.time()
    state.set_setting(conn, "sync:last_run", json.dumps({"at": now, "awake": state.awake_seconds(),
        "time": state.now(), "archived": report["archived"], "archive_errors": report["archive_errors"]}, ensure_ascii=False))
    alerts: list[str] = []
    rounds = int(state.get_setting(conn, "vectors:failures") or 0) + 1 if report["vectors"] == "unavailable" else 0
    state.set_setting(conn, "vectors:failures", str(rounds))
    if rounds >= ALERT_ROUNDS and models.provider("embedding") != "off":
        alerts.append(f"向量模型连续 {rounds} 轮调不通：{state.get_setting(conn, 'vectors:error')}；检索和指针退回关键词，新内容没有向量")
    failed = int(state.get_setting(conn, "rerank:failures") or 0)
    if failed >= RERANK_ALERT_SEARCHES and models.provider("rerank") != "off":
        alerts.append(f"重排模型最近 {failed} 次检索都调不通：{state.get_setting(conn, 'rerank:error')}；检索结果没经过重排")
    if report["archive_errors"]:
        alerts.append(f"原始存档：这轮有 {len(report['archive_errors'])} 个会话存不进去，转录被宿主删掉就没了，最近一个是 {report['archive_errors'][-1][:200]}")
    journal = config.state_root() / "logs" / "hooks.jsonl"
    hooked = last_hook_times(journal)
    newest: dict[str, float] = {}
    for transcript in transcripts:
        with contextlib.suppress(OSError):
            modified = transcript.version()[0]
            if transcript.host == "dsh" and modified - hooked.get("dsh", 0.0) > HOOK_SILENCE_HOURS * 3600:
                modified = dsh.last_turn(transcript.path)  # only a new turn runs hooks
            newest[transcript.host] = max(newest.get(transcript.host, 0.0), modified)
    for host, modified in newest.items():
        last = hooked.get(host, 0.0)
        if modified - last > HOOK_SILENCE_HOURS * 3600 and now - modified < 86400:
            since = f"自 {state.local_time(last)} 起" if last else "近来"
            hint = "，可能要在 Codex 里重新信任这些 Hook" if host == "codex" else ""
            alerts.append(f"{HOST_NAMES[host]} 有新会话，但 {journal} 里它的记忆 Hook {since}没有记录{hint}")
    error = state.get_setting(conn, "backup:error")
    if error and (target := config.backup_root()) and now - float(state.get_setting(conn, "backup:last") or 0) > BACKUP_ALERT_HOURS * 3600:
        alerts.append(f"备份到 {target} 已超过 {BACKUP_ALERT_HOURS} 小时没成功：{error}")
    # A save commits at once, so changes left uncommitted from one run to the next were made by hand or a save failed.
    dirty = "、".join(sorted(vault.uncommitted_paths(check=False)))
    if dirty and dirty == state.get_setting(conn, "vault:dirty"):
        alerts.append(f"记忆库有超过 15 分钟没提交的改动：{dirty[:200]}；确认后 save 或还原")
    state.set_setting(conn, "vault:dirty", dirty)
    installed, bridged = dsh_versions(conn)
    if installed and installed != bridged:
        alerts.append(f"DSH 已是 {installed}，记忆桥接是 {bridged or '未安装'}：DSH 里的记忆注入已失效，"
                      "在记忆统筹的系统页点「修复安装」（或运行 memoryctl setup）后重启 DSH")
    state.set_setting(conn, "alerts", json.dumps(alerts, ensure_ascii=False))


def status(conn) -> dict:
    """Last completed round (including empty ones) and the journal's most recent changes."""
    last_run = json.loads(state.get_setting(conn, "sync:last_run") or "null")
    journal = config.state_root() / "logs" / "sync.jsonl"
    try:
        runs = list(reversed(deque(state.jsonl_records(journal), maxlen=20)))
    except FileNotFoundError:
        runs = []
    latest = ({key: last_run[key] for key in ("time", "archived", "archive_errors")}
              if last_run and "archive_errors" in last_run else None)
    return {"latest": latest, "runs": runs}


def run(vector_budget: float | None = 60.0) -> dict:
    report: dict = {"status": "ok", "archived": 0, "archive_errors": []}
    with state.lock("sync", timeout=0) as locked:
        if not locked:
            return {**report, "status": "busy"}
        with contextlib.closing(state.connect()) as conn:
            try:
                transcripts = sources.find_transcripts()
                report["archived"], report["archive_errors"] = raw.archive(conn, transcripts)
                raw.refresh(conn)
                report["vectors"] = index.refresh(conn, budget_seconds=vector_budget, raw=True)  # also goes on with what an earlier run left unembedded
                if backed_up := backup_if_due(conn):
                    report["backup"] = backed_up
                record_health(conn, transcripts, report)
            except Exception as exc:  # the scheduled task runs under pythonw, where a traceback is seen by no one
                error = f"{type(exc).__name__}: {exc}"[:300]
                state.log("sync", {"status": "crashed", "error": error, "traceback": traceback.format_exc()[-3000:]})
                found = json.loads(state.get_setting(conn, "alerts") or "[]")
                state.set_setting(conn, "alerts", json.dumps([*found, f"后台存档这轮出错停下了：{error}（详情在 logs/sync.jsonl）"], ensure_ascii=False))
                raise
    if report["archived"] or report["archive_errors"] or report.get("backup"):
        state.log("sync", report)
    return report

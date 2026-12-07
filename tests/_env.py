"""A throwaway memory system for the tests: a Git Vault, host homes and a config, run as subprocesses."""
from __future__ import annotations

import contextlib
import http.server
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
import urllib.parse
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "runtime" / "scripts"
# A test module imports this one before any Runtime module: this is what puts the Runtime's scripts on its path.
sys.path.insert(0, str(SCRIPTS))
# The Runtime's own table, so the session variables cannot drift.
from memory_config import HOSTS


def char_vector(text: str) -> list[float]:
    vector = [0.0] * 64
    for char in text:
        vector[ord(char) % 64] += 1.0
    return vector


class FakeModel(http.server.ThreadingHTTPServer):
    """The embedding and rerank APIs on 127.0.0.1, recording each request in `calls`; `mode` "fail" answers 503,
    "broke" what 硅基流动 answers an empty account."""
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), FakeModelHandler)
        self.calls: list[dict] = []
        self.mode = ""
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class FakeModelHandler(http.server.BaseHTTPRequestHandler):
    """Serves the API paths and, under /v1, the local llama.cpp server's."""

    @property
    def model(self) -> FakeModel:
        assert isinstance(self.server, FakeModel)
        return self.server

    def do_GET(self) -> None:
        if self.path == "/v1/models":
            return self.reply(200, {"data": []})
        self.reply(404, {})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.path = self.path.removeprefix("/v1")
        if self.path == "/embeddings":  # texts close in characters are close; 违规 in a text rejects its request
            self.model.calls.append({"path": self.path, "auth": self.headers["Authorization"], "body": body})
            if self.model.mode:
                return self.fail()
            if any("违规" in text for text in body["input"]):
                return self.reply(400, {"error": {"message": "content rejected"}})
            return self.reply(200, {"data": [{"index": index, "embedding": char_vector(text)} for index, text in enumerate(body["input"])]})
        if self.path == "/rerank":  # puts the document holding 最相关 first
            self.model.calls.append({"path": self.path, "auth": self.headers["Authorization"], "body": body})
            if self.model.mode:
                return self.fail()
            order = sorted(range(len(body["documents"])), key=lambda index: "最相关" not in body["documents"][index])
            return self.reply(200, {"results": [{"index": index, "relevance_score": 0.5} for index in order[: body["top_n"]]]})

    def fail(self) -> None:
        if self.model.mode == "broke":
            return self.reply(402, {"code": 30001, "message": "Sorry, your account balance is insufficient", "data": None})
        return self.reply(503, {"error": {"message": "unavailable"}})

    def reply(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with contextlib.suppress(OSError):  # a client that timed out has gone
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def log_message(self, format: str, *args) -> None:
        pass


class MemoryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="memory-test-"))
        # unittest runs cleanups even when setUp fails; tearDown would be skipped.
        self.addCleanup(self.remove_root)
        self.vault = self.root / "vault"
        self.claude_home = self.root / "claude"
        self.codex_home = self.root / "codex"
        self.dsh_home = self.root / "dsh"
        self.antigravity_home = self.root / "antigravity"
        self.project_dir = self.root / "work" / "alpha"
        self.project_dir.mkdir(parents=True)
        self.excluded_dir = self.root / "work" / "scratch"
        self.excluded_dir.mkdir()
        self.model = FakeModel()
        self.addCleanup(self.model.server_close)
        self.addCleanup(self.model.shutdown)
        self.write_vault()
        self.config = self.root / "agent-memory.toml"
        self.write_config()
        self.env = {
            **os.environ,
            "AGENT_MEMORY_CONFIG": str(self.config),
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        for host in HOSTS.values():
            self.env.pop(host.session_variable, None)

    def write_config(self, *, rerank: bool = False, embedding: bool = False, dimensions: int = 64, threshold: float = 3.5) -> None:
        apis = f'[rerank]\nurl = "{self.model.url}/rerank"\napi_key = "rerank-key"\nmodel = "rerank"\n' if rerank else ""
        if embedding:
            apis += f'[embedding]\nurl = "{self.model.url}/embeddings"\napi_key = "embedding-key"\nmodel = "fake"\ndimensions = {dimensions}\n'
        self.config.write_text(
            textwrap.dedent(
                f"""
                memory_root = "{self.vault.as_posix()}"
                state_root = "{(self.root / 'state').as_posix()}"
                claude_home = "{self.claude_home.as_posix()}"
                codex_home = "{self.codex_home.as_posix()}"
                dsh_home = "{self.dsh_home.as_posix()}"
                dsh_app = "{(self.root / 'dsh-app').as_posix()}"
                antigravity_home = "{self.antigravity_home.as_posix()}"
                [nudge]
                context_growth_tokens = 1000
                [pointers]
                threshold = {threshold}
                """
            ) + apis,
            encoding="utf-8",
        )

    def remove_root(self) -> None:
        # Git writes its objects read-only, which rmtree cannot delete on Windows.
        shutil.rmtree(self.root, onexc=lambda func, path, _: (os.chmod(path, stat.S_IWRITE), func(path)))

    def write_vault(self) -> None:
        files = {
            "项目/README.md": f"# 项目归属\n\n| 项目名称 | project_id | 本机目录 | 职责 |\n| --- | --- | --- | --- |\n| 阿尔法 | alpha | {self.project_dir} | 测试项目 |\n",
            "项目/alpha/现状.md": "# 阿尔法：现状\n\n- 接口已经接好，缺重试。\n",
            "项目/alpha/待办.md": "# 阿尔法：待办\n\n- 补重试\n",
            "无归属/现状.md": "# 无归属：现状\n\n- 代理变量是为 Codex 设的。用完要删。\n",
        }
        for rel, text in files.items():
            path = self.vault / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(self.vault), *args], check=True, capture_output=True)

    # ---- running the Runtime ----

    def run_script(self, script: str, args: list[str], *, stdin: str = "", env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(SCRIPTS / script), *args],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**self.env, **(env or {})},
            check=False,
        )

    def memoryctl(self, *args: str, session: str = "", actor: str = "claude") -> subprocess.CompletedProcess:
        """memoryctl run as that host's session (each host sets its own variable), or as a human without one."""
        extra = {HOSTS[actor].session_variable: session} if session else {}
        return self.run_script("memoryctl.py", ["--actor", actor if session else "human", *args], env=extra)

    def hook(self, event: str, payload: dict, actor: str = "claude", *, env: dict | None = None) -> str:
        result = self.run_script("memory_hooks.py", [event, "--actor", actor], stdin=json.dumps(payload, ensure_ascii=False), env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout

    def context(self, output: str) -> str:
        """The text a hook injected, in Claude Code's shape or Antigravity's."""
        if not output.strip():
            return ""
        parsed = json.loads(output)
        if "injectSteps" in parsed:
            return parsed["injectSteps"][0]["systemMessage"]["systemMessage"]
        return parsed["hookSpecificOutput"]["additionalContext"]

    def open_session(self, payload: dict, actor: str = "claude") -> str:
        """What a session gets when it starts and a first message is sent: the brief waits for that message."""
        message = {"invocationNum": 0, "lastUserInput": "好"} if actor == "antigravity" else {"prompt": "好"}
        started = self.context(self.hook("session-start", payload, actor=actor))
        return started or self.context(self.hook("prompt-submit", {**payload, **message}, actor=actor))

    def start(self, session: str, cwd: Path | None = None) -> str:
        return self.open_session({"session_id": session, "cwd": str(cwd or self.project_dir)})

    def dsh_log(self, session_id: str, events: list[dict], *, cwd: Path | None = None, depth: int = 0, frames: int = 1,
                forked_from: str = "") -> Path:
        """A DSH session log: the header, then the events, compressed as `frames` zstd frames."""
        from compression import zstd

        header = {"type": "session", "version": 4, "id": session_id, "createdAt": 1791187200000,  # 2026-10-05 UTC
                  "cwd": str(cwd or self.project_dir), "isSeeded": bool(forked_from), "delegationDepth": depth}
        if forked_from:
            header["parentSession"] = forked_from
        lines = [json.dumps(record, ensure_ascii=False) + "\n" for record in (header, *events)]
        step = -(-len(lines) // frames)
        path = self.dsh_home / "sessions" / "--D-work--" / session_id / "session.v4.jsonl.zstd"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"".join(zstd.compress("".join(lines[i:i + step]).encode("utf-8")) for i in range(0, len(lines), step)))
        return path

    def antigravity_transcript(self, conversation: str, steps: list[dict], *, start_index: int = 0, append: bool = False) -> Path:
        path = self.antigravity_home / "brain" / conversation / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = "".join(json.dumps({"step_index": i, "status": "DONE", **step}, ensure_ascii=False) + "\n"
                        for i, step in enumerate(steps, start_index))
        with path.open("a" if append else "w", encoding="utf-8") as handle:
            handle.write(lines)
        return path

    def antigravity_conversation(self, steps: list[dict], *, workspace: Path | None = None, parent: str = "") -> tuple[str, Path]:
        """An Antigravity conversation: its transcript and its row in conversation_summaries.db."""
        conversation = str(uuid.uuid4())
        path = self.antigravity_transcript(conversation, steps)
        # As Antigravity writes them: file:///d%3A/...
        uris = json.dumps(["file:///" + urllib.parse.quote(workspace.as_posix(), safe="/")]) if workspace else ""
        with contextlib.closing(sqlite3.connect(self.antigravity_home / "conversation_summaries.db")) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS conversation_summaries (conversation_id text PRIMARY KEY, workspace_uris text NOT NULL,"
                         " parent_conversation_id text NOT NULL DEFAULT '', nesting_depth integer NOT NULL DEFAULT 0)")
            conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)", (conversation, uris, parent, 1 if parent else 0))
        return conversation, path

    def antigravity_side_thread(self, steps: list[dict], *, parent: str) -> tuple[str, Path]:
        """An Antigravity Quote side-thread: transcript plus a row in conversation_parents only."""
        conversation = str(uuid.uuid4())
        path = self.antigravity_transcript(conversation, steps)
        with contextlib.closing(sqlite3.connect(self.antigravity_home / "conversation_summaries.db")) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS conversation_parents (conversation_id text PRIMARY KEY, parent_id text NOT NULL)")
            conn.execute("INSERT INTO conversation_parents VALUES (?, ?)", (conversation, parent))
        return conversation, path

    def antigravity_conversation_db(self, conversation: str, *, parent: str = "", depth: int = 0) -> Path:
        """A per-conversation Antigravity DB carrying TrajectoryMetadata protobuf fields 5/17."""
        def varint(n: int) -> bytes:
            out = bytearray()
            while n >= 0x80:
                out.append((n & 0x7F) | 0x80)
                n >>= 7
            out.append(n)
            return bytes(out)

        blob = bytearray()
        cid_bytes = conversation.encode("utf-8")
        blob.extend(b"\x32" + varint(len(cid_bytes)) + cid_bytes)
        if parent:
            parent_bytes = parent.encode("utf-8")
            blob.extend(b"\x2a" + varint(len(parent_bytes)) + parent_bytes)
        if depth:
            blob.extend(b"\x88\x01" + varint(depth))
        db = self.antigravity_home / "conversations" / f"{conversation}.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS trajectory_metadata_blob (id text PRIMARY KEY, data blob)")
            conn.execute("INSERT OR REPLACE INTO trajectory_metadata_blob VALUES ('main', ?)", (bytes(blob),))
        return db

    # ---- Vault helpers ----

    def write(self, rel: str, text: str) -> Path:
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def read(self, rel: str) -> str:
        return (self.vault / rel).read_text(encoding="utf-8")

    def commit_all(self) -> None:
        for args in (["add", "-A"], ["commit", "-qm", "fixture"]):
            subprocess.run(["git", "-C", str(self.vault), *args], check=True, capture_output=True)

    def git_log(self) -> list[str]:
        return subprocess.run(["git", "-C", str(self.vault), "log", "--format=%s"], capture_output=True, check=False, text=True, encoding="utf-8").stdout.splitlines()

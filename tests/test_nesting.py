"""What the archive keeps of a session besides its talk (skills, files, usage), nested sessions, chunks and upgrades."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from pathlib import Path

import _env  # noqa: F401  (puts the Runtime's scripts on the path)
import memory_raw
from test_sync import HostSessionsTestCase


def claude_line(record: dict, session_id: str) -> str:
    return json.dumps({"timestamp": "2026-10-05T08:00:00Z", **record, "sessionId": session_id}, ensure_ascii=False, separators=(",", ":")) + "\n"


class NestingTestCase(HostSessionsTestCase):
    def claude_records(self, path: Path, records: list[dict]) -> Path:
        with path.open("a", encoding="utf-8") as handle:
            handle.writelines(claude_line(record, path.stem) for record in records)
        return path

    def json_out(self, *args: str) -> dict:
        result = self.memoryctl(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def sessions_found(self, query: str, *args: str) -> list[str]:
        return [chunk["session"] for chunk in self.json_out("retrieve", query, "--json", *args)["chunks"]]

    def state_sql(self, sql: str, *params) -> None:
        with contextlib.closing(sqlite3.connect(self.root / "state" / "state.sqlite")) as conn, conn:
            conn.execute(sql, params)

    def archive_head(self, host: str, session_id: str) -> dict:
        return json.loads((self.root / "state" / "archive" / host / f"{session_id}.jsonl").read_text(encoding="utf-8").splitlines()[0])


class ProfileTest(NestingTestCase):
    def used_session(self) -> Path:
        reply = {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 10, "cache_read_input_tokens": 100, "output_tokens": 5},
                 "content": [
                     {"type": "tool_use", "id": "s1", "name": "Skill", "input": {"skill": "grilling"}},
                     {"type": "tool_use", "id": "e1", "name": "Edit", "input": {"file_path": "D:/work/login.py", "old_string": "a", "new_string": "b"}},
                     {"type": "tool_use", "id": "x1", "name": "mcp__exa__web_search_exa", "input": {"query": "退避"}},
                     {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "D:/rt/memoryctl.cmd --actor claude show alpha"}},
                     {"type": "tool_use", "id": "a1", "name": "AskUserQuestion", "input": {}}]}
        return self.claude_records(self.claude_session(["修登录超时的根因"]), [
            {"type": "assistant", "message": reply},
            # One API message written over two lines, each repeating its usage, counts once.
            {"type": "assistant", "message": {**reply, "content": [{"type": "text", "text": "查好了"}]}},
            {"type": "user", "isMeta": True, "message": {"content": "Base directory for this skill: C:\\skills\\grilling\n\n# 拷问"}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "x1", "is_error": True, "content": "HTTP 402"},
                {"type": "tool_result", "tool_use_id": "a1",
                 "content": 'Your questions have been answered: "改哪"="改重试". You can now continue with these answers in mind.'}]}},
            {"type": "user", "message": {"content": "<command-message>提示词</command-message>\n<command-name>/提示词</command-name>\n"
                                                    "<command-args>写个周报</command-args>"}},
            {"type": "user", "message": {"content": "<command-name>/compact</command-name>"}},
        ])

    def test_a_session_keeps_what_it_used_changed_and_was_told(self) -> None:
        path = self.used_session()
        self.sync()
        shown = self.json_out("show-session", path.stem[-8:])
        talk = [(entry["kind"], entry["text"]) for entry in shown["entries"] if entry["kind"] in ("用户", "技能", "文件", "报错", "命令")]
        self.assertEqual(talk, [("用户", "修登录超时的根因"), ("文件", "D:/work/login.py"), ("技能", "grilling"),
                                ("报错", "mcp__exa__web_search_exa: HTTP 402"), ("用户", '"改哪"="改重试".'), ("用户", "/提示词 写个周报")])
        self.assertEqual(shown["models"], {"claude-opus-5-5": 1})
        self.assertEqual(shown["tokens"], {"input": 10, "cached": 100, "output": 5})
        self.assertEqual(shown["skills"], {"grilling": 1})
        self.assertEqual(shown["tools"]["mcp__exa__web_search_exa"], 1)

        key = f"claude:{path.stem}"
        self.assertEqual(self.sessions_found("登录超时", "--skill", "grilling"), [key])
        self.assertEqual(self.sessions_found("登录超时", "--skill", "pptx"), [])
        self.assertEqual(self.sessions_found("登录超时", "--file", "login.py"), [key])
        self.assertEqual(self.sessions_found("登录超时", "--model", "opus", "--host", "claude"), [key])
        self.assertEqual(self.sessions_found("登录超时", "--host", "codex"), [])
        text = self.memoryctl("retrieve", "登录超时").stdout
        self.assertIn("claude-opus-5-5 · 技能 grilling · 改了 1 个文件：login.py", text)

        insights = self.json_out("insights")
        self.assertEqual(insights["skills"], [{"name": "grilling", "count": 1, "sessions": 1}])
        self.assertEqual(insights["mcp"], [{"name": "exa", "count": 1, "sessions": 1}])
        self.assertEqual(insights["tokens"], {"claude": {"input": 10, "cached": 100, "output": 5}})
        self.assertIn("health", insights)

    def test_dsh_shell_calls_fail_by_their_job_and_skills_and_files_come_from_tool_calls(self) -> None:
        def call(call_id: str, name: str, arguments: dict) -> dict:
            return {"type": "tool/call", "time": 1791187201000, "data": {"callId": call_id, "name": name, "arguments": json.dumps(arguments)}}

        self.dsh_log(f"session-{uuid.uuid4()}", [
            {"type": "user/message", "time": 1791187200000, "data": {"content": [{"type": "text", "text": "跑一下测试"}], "source": {"kind": "user"}}},
            {"type": "assistant/message", "time": 1791187201000, "data": {
                "message": {"content": [{"type": "text", "text": "好"}], "source": {"provider": "deepseek", "model": "deepseek-flash"}},
                "usage": {"inputTokens": 7, "cacheReadTokens": 70, "outputTokens": 3}}},
            call("c1", "pwsh", {"command": "pytest -q"}),
            {"type": "tool/result", "time": 1791187202000, "data": {"message": {"toolCallId": "c1", "isError": False,
                                                                               "content": [{"type": "text", "text": "1 failed\n[exit code: 1]"}]}}},
            {"type": "job/settled", "time": 1791187202000, "data": {"toolCall": {"callId": "c1"}, "kind": "pwsh", "status": "done", "detail": "exit code: 1"}},
            call("c2", "skill", {"name": "grilling"}),
            call("c3", "edit", {"file_path": "D:/work/app.py", "old_string": "a", "new_string": "b"}),
        ])
        self.sync()
        archived = self.archive_texts()
        for kept in ('"命令", "text": "pytest -q"', '"报错", "text": "1 failed', '"技能", "text": "grilling"', '"文件", "text": "D:/work/app.py"',
                     '"deepseek-flash": 1'):
            self.assertIn(kept, archived)


    def test_a_codex_rollout_without_usage_records_takes_its_model_from_each_turn(self) -> None:
        path = self.codex_session("查一下构建")
        with path.open("a", encoding="utf-8") as handle:
            handle.write("\n" + json.dumps({"type": "turn_context", "payload": {"turn_id": "t1", "model": "gpt-6.2-sol"}}))
        self.sync()
        self.assertIn('"gpt-6.2-sol": 1', self.archive_texts())


class NestedSessionTest(NestingTestCase):
    def delegating_session(self, thread: str, text: str, cwd: Path | None = None) -> Path:
        """A Claude session that ran a task through a delegating tool, whose output names the thread it ran in."""
        return self.claude_records(self.claude_session([text], cwd=cwd), [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "d1", "name": "Bash", "input": {"command": "node codex-delegate.mjs task.md"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "d1",
                                                      "content": f"做完了\n\n---\nthread: {thread}\nchanges: none"}]}},
        ])

    def test_a_delegated_task_nests_under_the_session_that_named_it_and_hides_with_it(self) -> None:
        thread, hidden = str(uuid.uuid4()), str(uuid.uuid4())
        self.codex_session("委派出去的重构", session_id=thread, thread_source="codex-delegate")
        self.codex_session("无痕里委派的活", session_id=hidden, thread_source="codex-delegate")
        parent = self.delegating_session(thread, "把重构交给 GPT")
        secret = self.delegating_session(hidden, "测一下推理")
        self.hook("prompt-submit", {"session_id": secret.stem, "cwd": str(self.project_dir), "prompt": "无痕"})
        self.sync()

        shown = self.json_out("show-session", parent.stem[-8:])
        self.assertEqual(shown["children"], [{"session": f"codex:{thread}", "role": "delegate", "title": "委派出去的重构"}])
        self.assertEqual(self.sessions_found("重构"), [f"claude:{parent.stem}"])
        self.assertIn(f"codex:{thread}", self.sessions_found("重构", "--nested"))
        self.assertNotIn("无痕里委派的活", self.archive_texts())
        listed = {item["session"]: item for project in self.json_out("overview")["projects"] for item in project["archived"]}
        self.assertEqual((listed[f"codex:{thread}"]["parent"], listed[f"codex:{thread}"]["role"]), (f"claude:{parent.stem}", "delegate"))

        # Deleting a session takes what is nested under it along.
        self.assertEqual(self.memoryctl("delete-archive", parent.stem[-8:]).returncode, 0)
        self.assertFalse((self.root / "state" / "archive" / "codex" / f"{thread}.jsonl").exists())

    def test_what_an_incognito_session_started_stays_out_at_any_depth(self) -> None:
        root, child, delegate = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        path = self.codex_session("无痕的主线", session_id=root)
        # It ran a delegating tool as a plain shell call; the output names the thread the task ran in.
        with path.open("a", encoding="utf-8") as handle:
            for record in ({"type": "response_item", "payload": {"type": "function_call", "name": "shell_command", "call_id": "d1",
                                                                  "arguments": json.dumps({"command": "node codex-delegate.mjs task.md"})}},
                           {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "d1",
                                                                  "output": f"做完了\n---\nthread: {delegate}\nchanges: none"}}):
                handle.write("\n" + json.dumps(record, ensure_ascii=False))
        self.hook("prompt-submit", {"session_id": root, "cwd": str(self.project_dir), "prompt": "无痕"}, actor="codex")
        self.codex_session("子代理的活", session_id=child, parent=root)
        self.codex_session("孙代理的活", parent=child)
        self.codex_session("委派出去的活", session_id=delegate, thread_source="codex-delegate")
        self.sync()
        archived = self.archive_texts()
        for hidden in ("无痕的主线", "子代理的活", "孙代理的活", "委派出去的活"):
            self.assertNotIn(hidden, archived)

    def test_a_task_handed_off_from_an_excluded_directory_stays_out(self) -> None:
        thread = str(uuid.uuid4())
        self.codex_session("排除目录里委派的活", session_id=thread, thread_source="codex-delegate")
        self.delegating_session(thread, "排除目录里的提问", cwd=self.excluded_dir)
        self.memoryctl("exclude", str(self.excluded_dir))
        self.sync()
        self.assertNotIn("排除目录里委派的活", self.archive_texts())

    def test_an_upgrade_holds_out_a_task_an_incognito_session_handed_off_before_receipts_were_read(self) -> None:
        thread = str(uuid.uuid4())
        secret = self.delegating_session(thread, "测一下推理")
        self.hook("prompt-submit", {"session_id": secret.stem, "cwd": str(self.project_dir), "prompt": "无痕"})
        self.sync()
        # As an older Runtime left it: the session held out, nothing known of the task it handed off.
        self.state_sql("DELETE FROM events WHERE kind='incognito' AND session=?", f"codex:{thread}")
        self.state_sql("UPDATE settings SET value='1' WHERE key='archive:format'")
        self.codex_session("无痕里委派的活", session_id=thread, thread_source="codex-delegate")
        self.sync()
        self.assertNotIn("无痕里委派的活", self.archive_texts())

    def test_a_sub_agent_archived_before_its_session_turned_incognito_leaves(self) -> None:
        parent = self.claude_session(["查一下登录接口"])
        agent = parent.parent / parent.stem / "subagents" / "agent-e5f6.jsonl"
        agent.parent.mkdir(parents=True)
        agent.write_text(claude_line({"type": "user", "isSidechain": True, "message": {"content": "子代理读到的秘密"}}, parent.stem), encoding="utf-8")
        self.sync()
        self.assertIn("子代理读到的秘密", self.archive_texts())
        self.state_sql("INSERT INTO events (session, kind, item, at) VALUES (?, 'incognito', '', '2026-10-05T08:00:00+00:00')", f"claude:{parent.stem}")
        self.append_claude(parent, ["再问一句"], self.project_dir)
        self.sync()
        self.assertNotIn("子代理读到的秘密", self.archive_texts())

    def test_a_claude_sub_agent_is_archived_under_its_session(self) -> None:
        parent = self.claude_session(["查一下登录接口"])
        child = parent.parent / parent.stem / "subagents" / "agent-a1b2.jsonl"
        child.parent.mkdir(parents=True)
        child.write_text(claude_line({"type": "user", "isSidechain": True, "message": {"content": "子代理去读登录代码"}}, parent.stem)
                         + claude_line({"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "读完了"}]}},
                                       parent.stem), encoding="utf-8")
        self.sync()
        head = json.loads((self.root / "state" / "archive" / "claude" / "agent-a1b2.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((head["parent"], head["role"]), (f"claude:{parent.stem}", "subagent"))
        # The session it belongs to is still archived as itself, not as a fork of the agent's.
        self.assertTrue((self.root / "state" / "archive" / "claude" / f"{parent.stem}.jsonl").exists())


class ChunkTest(NestingTestCase):
    def test_chunks_hold_talk_errors_and_files_and_a_short_reply_keeps_its_topic(self) -> None:
        path = self.claude_session([])
        self.claude_records(path, [
            {"type": "user", "cwd": str(self.project_dir), "message": {"content": "把登录接口的重试改成指数退避"}},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "我是CLAUDE————————————\n\n好，先跑测试"},
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "npm test -- login"}},
                {"type": "tool_use", "id": "t2", "name": "Edit", "input": {"file_path": "D:\\work\\retry.ts"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "AssertionError 退避上限"}]}},
            {"type": "user", "message": {"content": "继续"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "上限改好了"}]}},
        ])
        self.config.write_text(self.config.read_text(encoding="utf-8")
                               + "[archive]\nstrip_patterns = ['^我是(?:CLAUDE|GEMINI)—+\\s*']\n", encoding="utf-8")
        self.sync()
        chunks = [chunk["text"] for chunk in self.json_out("retrieve", "指数退避 上限", "--json", "--limit", "5")["chunks"]]
        first = next(text for text in chunks if text.startswith("用户：把登录接口"))
        self.assertIn("报错：AssertionError 退避上限", first)
        self.assertIn("改动：retry.ts", first)
        self.assertNotIn("npm test", first)
        self.assertNotIn("我是CLAUDE", first)
        self.assertTrue(any(text.startswith("用户（接着：把登录接口的重试改成指数退避）：继续") for text in chunks))

        turns = self.memoryctl("show-session", path.stem[-8:], "--turn", "2", "--around", "0").stdout
        self.assertIn("## 第 2 轮\n用户：继续\n助手：上限改好了", turns)
        self.assertNotIn("第 1 轮", turns)


class UpgradeTest(NestingTestCase):
    def test_an_old_archive_is_cleaned_by_the_current_rules_once(self) -> None:
        session_id = str(uuid.uuid4())
        path = self.root / "state" / "archive" / "codex" / f"{session_id}.jsonl"
        path.parent.mkdir(parents=True)
        records = [
            {"session": f"codex:{session_id}", "cwd": str(self.project_dir), "started": "2026-10-05T08:00:00+00:00"},
            {"kind": "用户", "text": "主线程里问的", "at": "2026-10-05T08:00:00+00:00"},
            {"kind": "用户", "text": "Side conversation boundary.\n\nEverything before this boundary is inherited history.", "at": "2026-10-05T08:01:00+00:00"},
            {"kind": "用户", "text": "# Files mentioned by the user:\n\n## 图.png: C:/图.png\n\n## My request:\n帮我看图\n\n"
                                     "<image name=[Image #1] path=\"C:\\图.png\">\n</image>", "at": "2026-10-05T08:02:00+00:00"},
            {"kind": "命令", "text": "cd D:/work && D:/rt/memoryctl.cmd --actor codex show alpha", "at": "2026-10-05T08:02:01+00:00"},
            {"kind": "命令", "text": 'pwsh -NoProfile -Command "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; git status"',
             "at": "2026-10-05T08:02:02+00:00"},
        ]
        path.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")
        self.sync()
        head, *entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(head["role"], "side")
        self.assertEqual([(entry["kind"], entry["text"]) for entry in entries], [("用户", "（附件：图.png）\n帮我看图"), ("命令", "git status")])
        with contextlib.closing(sqlite3.connect(self.root / "state" / "state.sqlite")) as conn:
            self.assertEqual(conn.execute("SELECT value FROM settings WHERE key='archive:format'").fetchone()[0], memory_raw.ARCHIVE_FORMAT)

    def test_an_upgrade_reads_transcripts_again_but_leaves_deleted_sessions_out(self) -> None:
        self.claude_session(["留着的会话"])
        gone = self.claude_session(["删掉的会话"])
        agent = gone.parent / gone.stem / "subagents" / "agent-c3d4.jsonl"
        agent.parent.mkdir(parents=True)
        agent.write_text(claude_line({"type": "user", "isSidechain": True, "message": {"content": "删掉会话的子代理"}}, gone.stem), encoding="utf-8")
        self.sync()
        self.assertEqual(self.memoryctl("delete-archive", gone.stem[-8:]).returncode, 0)
        self.state_sql("UPDATE settings SET value='1' WHERE key='archive:format'")
        self.sync()
        archived = self.archive_texts()
        self.assertIn("留着的会话", archived)
        for deleted in ("删掉的会话", "删掉会话的子代理"):
            self.assertNotIn(deleted, archived)

    def test_a_cut_off_compressed_rollout_is_one_error_and_the_rest_are_archived(self) -> None:
        from compression import zstd
        self.claude_session(["照常存档的会话"])
        broken = self.codex_home / "sessions" / "2026" / "10" / "05" / f"rollout-2026-10-05T08-00-00-{uuid.uuid4()}.jsonl.zst"
        broken.parent.mkdir(parents=True, exist_ok=True)
        broken.write_bytes(zstd.compress(("{\"type\":\"event_msg\"}\n" * 2000).encode())[:-20])
        report = self.json_out("sync", "--json")
        self.assertIn("照常存档的会话", self.archive_texts())
        self.assertEqual(len(report["archive_errors"]), 1)
        self.assertIn(broken.name.removesuffix(".jsonl.zst")[-36:], report["archive_errors"][0])

    def test_an_upgrade_moves_a_merged_side_thread_out_of_its_root_once_it_has_its_own_archive(self) -> None:
        def ask(text: str, at: str) -> list[dict]:
            return [{"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": at, "content": f"<USER_REQUEST>{text}</USER_REQUEST>"},
                    {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": at, "content": f"答{text}"}]
        root, _ = self.antigravity_conversation(ask("主线的问题", "2026-10-05T08:00:00Z"), workspace=self.project_dir)
        side, _ = self.antigravity_side_thread(ask("旁边问一句", "2026-10-05T08:05:00Z"), parent=root)
        self.sync()
        # As an older Runtime archived it: the side thread merged into its root, no archive of its own.
        folder = self.root / "state" / "archive" / "antigravity"
        merged = (folder / f"{side}.jsonl").read_text(encoding="utf-8").splitlines()[1:]
        with (folder / f"{root}.jsonl").open("a", encoding="utf-8") as handle:
            handle.writelines(line + "\n" for line in merged)
        (folder / f"{side}.jsonl").unlink()
        self.state_sql("DELETE FROM archive_sources")
        self.state_sql("UPDATE settings SET value='2' WHERE key='archive:format'")
        self.sync()
        self.assertNotIn("旁边问一句", (folder / f"{root}.jsonl").read_text(encoding="utf-8"))
        self.assertIn("旁边问一句", (folder / f"{side}.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(self.archive_head("antigravity", side)["role"], "side")

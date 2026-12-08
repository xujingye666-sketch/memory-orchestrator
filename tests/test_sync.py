"""The scheduled run: host sessions go to the raw archive, which search and pointers then read."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import unittest
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import _env
import memory_index
import memory_models


class HostSessionsTestCase(_env.MemoryTestCase):
    def claude_session(self, messages: list[str], *, cwd: Path | None = None) -> Path:
        path = self.claude_home / "projects" / "D--work" / f"{uuid.uuid4()}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.append_claude(path, messages, cwd or self.project_dir)
        return path

    def append_claude(self, path: Path, messages: list[str], cwd: Path) -> None:
        with path.open("a", encoding="utf-8") as handle:
            for text in messages:
                for record in (
                    {"type": "user", "cwd": str(cwd), "timestamp": "2026-10-05T08:00:00Z",
                     "message": {"role": "user", "content": f"<system-reminder>注入</system-reminder>{text}"}},
                    {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "想"}, {"type": "text", "text": f"已{text}"}]}},
                ):
                    # Claude Code writes compact JSON, which the reader's line filter relies on.
                    handle.write(json.dumps({**record, "sessionId": path.stem}, ensure_ascii=False, separators=(",", ":")) + "\n")

    def codex_session(self, text: str, *, archived: bool = False, parent: str = "", session_id: str = "",
                      thread_source: str = "user", forked_from: str = "") -> Path:
        session_id = session_id or str(uuid.uuid4())
        folder = self.codex_home / ("archived_sessions" if archived else "sessions/2026/10/05")
        path = folder / f"rollout-2026-10-05T08-00-00-{session_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        records = [
            {"type": "session_meta", "payload": {"id": session_id, "cwd": str(self.project_dir), "timestamp": "2026-10-05T08:00:00Z",
                                                 "parent_thread_id": parent or None, "thread_source": thread_source,
                                                 "forked_from_id": forked_from or None}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md instructions"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "完成"}]}},
        ]
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records), encoding="utf-8")
        return path

    def sync(self, mode: str = ""):
        self.model.mode = mode
        return self.memoryctl("sync")

    def calls(self) -> list[dict]:
        return self.model.calls

    def dsh_session(self, text: str, *, depth: int = 0) -> Path:
        session_id = str(uuid.uuid4()) if depth else f"session-{uuid.uuid4()}"
        user = {"type": "user/message", "time": 1791187200000,
                "data": {"content": [{"type": "text", "text": text}], "source": {"kind": "user"}, "role": "user"}}
        injected = {"type": "user/message", "time": 1791187200000,
                    "data": {"content": [{"type": "text", "text": "Current runtime context"}], "source": {"kind": "runtime-context"}}}
        reply = {"type": "assistant/message", "time": 1791187201000, "data": {"message": {"role": "assistant", "content": [
            {"type": "reasoning", "text": "想"}, {"type": "text", "text": "完成"}, {"type": "tool-call", "name": "pwsh", "arguments": "{}"}]},
            "usage": {"inputTokens": 900, "cacheReadTokens": 0}}}
        return self.dsh_log(session_id, [injected, user, reply], depth=depth, frames=2)

    def archive_texts(self) -> str:
        return "".join(path.read_text(encoding="utf-8") for path in (self.root / "state" / "archive").glob("*/*.jsonl"))


class ScheduledRunTest(HostSessionsTestCase):
    def test_every_host_is_archived_and_sub_agents_stay_out_of_plain_search(self) -> None:
        self.claude_session(["克劳德的活"])
        self.codex_session("库德克斯的活")
        self.codex_session("子代理甲的活", parent="parent-thread")
        self.codex_session("子代理丁的活", thread_source="codex-delegate")
        self.dsh_session("深度的活")
        self.dsh_session("子代理乙的活", depth=1)
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = self.archive_texts()
        for kept in ("克劳德的活", "库德克斯的活", "深度的活", "子代理甲的活", "子代理丁的活", "子代理乙的活"):
            self.assertIn(kept, text)
        for dropped in ("AGENTS.md", "Current runtime context", "想"):
            self.assertNotIn(dropped, text)
        self.assertEqual(list(self.vault.rglob("日志/*.md")), [])
        self.assertEqual(self.calls(), [])
        plain = json.loads(self.memoryctl("retrieve", "子代理", "--json").stdout)["chunks"]
        self.assertEqual(plain, [])
        nested = json.loads(self.memoryctl("retrieve", "子代理", "--json", "--nested").stdout)["chunks"]
        self.assertEqual(len({chunk["session"] for chunk in nested}), 3)

    def test_a_forked_claude_session_is_archived_as_part_of_its_origin(self) -> None:
        origin = self.claude_session(["修好登录超时"])
        # A fork starts with copies of the origin's records, including their sessionId.
        fork = origin.with_name(f"{uuid.uuid4()}.jsonl")
        fork.write_bytes(origin.read_bytes())
        self.append_claude(fork, ["再加重试"], self.project_dir)
        self.sync()
        archived = list((self.root / "state" / "archive" / "claude").glob("*.jsonl"))
        self.assertEqual([path.stem for path in archived], [origin.stem])
        entries = [json.loads(line) for line in archived[0].read_text(encoding="utf-8").splitlines()[1:]]
        self.assertEqual([entry["text"] for entry in entries if entry["kind"] == "用户"], ["修好登录超时", "再加重试"])
        # Rolling back a save made in the fork names the fork's own key; the archive holding it goes.
        forget = (f"import contextlib, memory_raw, memory_state\n"
                  f"with contextlib.closing(memory_state.connect()) as conn: memory_raw.delete_session(conn, 'claude:{fork.stem}')")
        self.assertEqual(subprocess.run([sys.executable, "-c", forget], cwd=_env.SCRIPTS, env=self.env, capture_output=True, check=False).returncode, 0)
        self.assertFalse(archived[0].exists())

    def test_incognito_sessions_and_their_forks_are_not_archived(self) -> None:
        secret = self.claude_session(["测一下推理"])
        self.claude_session(["修好登录超时"])
        fork = secret.with_name(f"{uuid.uuid4()}.jsonl")
        fork.write_bytes(secret.read_bytes())
        self.append_claude(fork, ["分叉里再测一题"], self.project_dir)
        self.hook("prompt-submit", {"session_id": secret.stem, "cwd": str(self.project_dir), "prompt": "无痕"})
        self.sync()
        text = self.archive_texts()
        self.assertIn("修好登录超时", text)
        for kept_out in ("测一下推理", "分叉里再测一题"):
            self.assertNotIn(kept_out, text)

    def test_a_forked_codex_thread_of_an_incognito_one_is_not_archived(self) -> None:
        origin = self.codex_session("测一下推理")
        origin_id = origin.stem[-36:]
        self.codex_session("分叉里再测一题", forked_from=origin_id)
        self.codex_session("修好登录超时")
        self.hook("prompt-submit", {"session_id": origin_id, "cwd": str(self.project_dir), "prompt": "无痕"}, actor="codex")
        self.sync()
        text = self.archive_texts()
        self.assertIn("修好登录超时", text)
        for kept_out in ("测一下推理", "分叉里再测一题"):
            self.assertNotIn(kept_out, text)

    def test_a_forked_dsh_session_of_an_incognito_one_is_not_archived(self) -> None:
        origin = self.dsh_session("测一下推理")
        fork = f"session-{uuid.uuid4()}"
        self.dsh_log(fork, [{"type": "user/message", "time": 1791187200000, "data": {
            "content": [{"type": "text", "text": "分叉里再测一题"}], "source": {"kind": "user"}, "role": "user"}}], forked_from=origin.parent.name)
        self.hook("prompt-submit", {"session_id": origin.parent.name, "cwd": str(self.project_dir), "prompt": "无痕"}, actor="dsh")
        self.sync()
        self.assertNotIn("测一下推理", self.archive_texts())
        self.assertNotIn("分叉里再测一题", self.archive_texts())

    def test_an_archive_written_just_before_the_session_turned_incognito_goes(self) -> None:
        secret = self.claude_session(["测一下推理"])
        self.sync()
        self.assertIn("测一下推理", self.archive_texts())
        self.hook("prompt-submit", {"session_id": secret.stem, "cwd": str(self.project_dir), "prompt": "无痕"})
        self.append_claude(secret, ["再测一题"], self.project_dir)
        self.sync()
        self.assertNotIn("测一下推理", self.archive_texts())

    def test_this_session_can_be_put_under_a_project_before_the_scheduled_run(self) -> None:
        path = self.claude_session(["转交滨江的图纸"], cwd=self.root / "elsewhere")
        self.assertIn("归到 阿尔法", self.memoryctl("move-session", "alpha", session=path.stem).stdout)
        found = json.loads(self.memoryctl("retrieve", "滨江图纸", "--json", "--project-id", "alpha").stdout)
        self.assertEqual([chunk["session"] for chunk in found["chunks"]], [f"claude:{path.stem}"])

    def test_antigravity_conversation_is_archived_under_its_workspace_without_injected_steps(self) -> None:
        steps = [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-10-05T08:00:00Z",
             "content": "<USER_REQUEST>\n修反重力的登录\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n本地时间\n</ADDITIONAL_METADATA>"},
            {"source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "钩子注入的开场"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "thinking": "想", "tool_calls": [
                {"name": "run_command", "args": {"CommandLine": "npm run login-test"}}]},
            {"source": "MODEL", "type": "GENERIC", "content": "Command exited with code 1.\n\nCommand output:\n登录接口 502"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "view_file", "args": {"AbsolutePath": "x"}}]},
            {"source": "MODEL", "type": "GENERIC", "content": "Command exited with code 2. 读到的文件正文"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "content": "登录修好了"},
        ]
        conversation, _ = self.antigravity_conversation(steps, workspace=self.project_dir)
        # A sub-agent is asked by its parent's message, not by the user.
        subagent, _ = self.antigravity_conversation([
            {"source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": f"<SYSTEM_MESSAGE>\n[Message] timestamp=2026-10-05T08:01:00Z "
             f"sender={conversation} priority=normal content=子代理丙的活\n</SYSTEM_MESSAGE>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "content": "丙做完了"}], parent=conversation)
        self.sync()
        archived = self.root / "state" / "archive" / "antigravity" / f"{conversation}.jsonl"
        head, *entries = [json.loads(line) for line in archived.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(Path(head["cwd"]), self.project_dir)
        self.assertEqual([(e["kind"], e["text"]) for e in entries], [
            ("用户", "修反重力的登录"), ("命令", "npm run login-test"),
            ("报错", "Command exited with code 1.\n登录接口 502"), ("助手", "登录修好了")])
        result = self.memoryctl("retrieve", "反重力 登录", "--json", "--project-id", "alpha")
        self.assertIn("修反重力的登录", json.loads(result.stdout)["chunks"][0]["text"])
        # Its sub-agent is archived under it, in its project, and out of a plain search.
        _, *asked = [json.loads(line) for line in (archived.parent / f"{subagent}.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["kind"], e["text"]) for e in asked], [("用户", "子代理丙的活"), ("助手", "丙做完了")])
        self.assertEqual(json.loads(self.memoryctl("retrieve", "子代理丙", "--json").stdout)["chunks"], [])
        nested = json.loads(self.memoryctl("retrieve", "子代理丙", "--json", "--nested", "--project-id", "alpha").stdout)["chunks"]
        self.assertEqual(len(nested), 1)

    def test_an_antigravity_conversation_not_yet_listed_waits_without_an_error(self) -> None:
        steps = [{"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-10-05T08:00:00Z",
                  "content": "<USER_REQUEST>还没入库的对话</USER_REQUEST>"}]
        self.antigravity_conversation(steps, workspace=self.project_dir)
        waiting = str(uuid.uuid4())
        path = self.antigravity_transcript(waiting, steps)
        report = json.loads(self.memoryctl("sync", "--json").stdout)
        self.assertEqual((report["archived"], report["archive_errors"]), (1, []))
        old = time.time() - 25 * 3600
        os.utime(path, (old, old))
        self.assertIn(waiting, json.loads(self.memoryctl("sync", "--json").stdout)["archive_errors"][0])

    def test_antigravity_side_threads_nest_under_their_parent_and_a_new_subagent_waits(self) -> None:
        parent, _ = self.antigravity_conversation([
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-10-05T08:00:00Z",
             "content": "<USER_REQUEST>\n主问题一\n</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-10-05T08:00:05Z", "content": "主回复一"},
        ], workspace=self.project_dir)
        quote_step = {
            "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-10-05T08:05:00Z",
            "content": (
                "<USER_REQUEST>\n@[Quote] 为什么这么做\n</USER_REQUEST>\n"
                "<ADDITIONAL_METADATA>\nThe current local time is: 2026-10-05T16:05:00+08:00.\n\n"
                "The user has mentioned some items in the form @[ITEM]. Here is extra information:\n\n"
                "@[Quote] is a [Text Block]:\n用连接池复用连接\n</ADDITIONAL_METADATA>"
            ),
        }
        side1, _ = self.antigravity_side_thread([
            quote_step,
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-10-05T08:05:05Z", "content": "减少握手延迟"},
        ], parent=parent)
        side2, _ = self.antigravity_side_thread([
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-10-05T08:07:00Z",
             "content": "<USER_REQUEST>再细说一下</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-10-05T08:07:05Z", "content": "就是保活"},
        ], parent=side1)
        # A brand-new subagent not yet in conversation_summaries.db waits for its row.
        sub_only = str(uuid.uuid4())
        self.antigravity_transcript(sub_only, [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-10-05T08:08:00Z",
             "content": "<USER_REQUEST>子代理丁的活</USER_REQUEST>"},
        ])
        self.antigravity_conversation_db(sub_only, parent=parent, depth=1)

        report = json.loads(self.memoryctl("sync", "--quick", "--json").stdout)
        self.assertEqual(report["archive_errors"], [])
        archive_dir = self.root / "state" / "archive" / "antigravity"
        self.assertFalse((archive_dir / f"{sub_only}.jsonl").exists())
        _, *entries = [json.loads(line) for line in (archive_dir / f"{parent}.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["kind"], e["text"]) for e in entries], [("用户", "主问题一"), ("助手", "主回复一")])
        heads = {side: json.loads((archive_dir / f"{side}.jsonl").read_text(encoding="utf-8").splitlines()[0]) for side in (side1, side2)}
        self.assertEqual((heads[side1]["parent"], heads[side1]["role"]), (f"antigravity:{parent}", "side"))
        self.assertEqual(heads[side2]["parent"], f"antigravity:{side1}")
        shown = json.loads(self.memoryctl("show-session", parent[-8:]).stdout)
        self.assertEqual([child["session"] for child in shown["children"]], [f"antigravity:{side1}"])
        # A side thread is the user's own question, so a plain search reads it.
        found = json.loads(self.memoryctl("retrieve", "握手延迟", "--json").stdout)["chunks"]
        self.assertEqual(found[0]["session"], f"antigravity:{side1}")
        self.assertIn("「用连接池复用连接」 为什么这么做", found[0]["text"])

    def test_closing_an_old_dsh_session_is_not_taken_for_hooks_gone_silent(self) -> None:
        now = time.time() * 1000
        self.dsh_log(f"session-{uuid.uuid4()}", [{"type": "turn/start", "time": now - 30 * 3600_000, "data": {"turn": 1}},
                                                 {"type": "session/end-seed", "time": now, "data": {}}])
        self.sync()
        self.assertNotIn("记忆系统告警", self.start("s1"))
        self.dsh_log(f"session-{uuid.uuid4()}", [{"type": "turn/start", "time": now - 3600_000, "data": {"turn": 1}}])
        self.sync()
        self.assertIn("DeepSeek Harness 有新会话", self.start("s2"))


class EmbeddingApiTest(HostSessionsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.write_config(embedding=True)
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- 图书馆拆迁后改图纸\n- 违规内容的一条\n")

    def retrieve(self, query: str) -> str:
        result = self.memoryctl("retrieve", query)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_a_rejected_text_holds_up_no_other_and_is_tried_again(self) -> None:
        self.assertIn("vectors=partial", self.memoryctl("index").stdout)
        self.assertNotIn("只按关键词", self.retrieve("图书馆"))
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- 图书馆拆迁后改图纸\n")
        self.assertIn("vectors=synced", self.memoryctl("index").stdout)

    def test_an_empty_account_is_told_from_a_rate_limit_by_its_words(self) -> None:
        arrears = json.dumps({"error": {"code": "1113", "message": "您的账户已欠费，请充值后重试"}}, ensure_ascii=False)
        limited = json.dumps({"error": {"code": "1302", "message": "您的账户已达到速率限制，请您控制请求频率"}}, ensure_ascii=False)
        self.assertTrue(memory_models.http_reason(429, arrears).startswith("余额不足"))
        self.assertTrue(memory_models.http_reason(429, limited).startswith("请求太频繁被限流"))

    def test_rejected_batch_retries_only_within_the_remaining_budget(self) -> None:
        with contextlib.closing(sqlite3.connect(":memory:")) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT '' AS title, '甲' AS text UNION ALL SELECT '', '乙'").fetchall()
        clock = iter((0.0, 4.9, 5.0))
        with (patch.object(memory_index, "time", SimpleNamespace(monotonic=lambda: next(clock))),
              patch.object(memory_models, "embed", side_effect=(memory_models.ModelRejected("批次被拒收"), [[1.0]])) as embed):
            result = memory_index.embed_rows(rows, deadline=5.0)
        self.assertEqual(result, [(rows[0], [1.0])])
        self.assertEqual(embed.call_count, 2)
        self.assertAlmostEqual(embed.call_args.args[1], 0.1)

    def test_a_failing_api_leaves_keywords_and_is_reported_after_some_rounds(self) -> None:
        self.model.mode = "fail"
        output = self.retrieve("图书馆")
        self.assertIn("只按关键词", output)
        self.assertIn("图书馆拆迁后改图纸", output)
        for _ in range(3):
            self.sync(mode="fail")
        self.assertNotIn("向量模型连续", self.start("s1"))
        self.sync(mode="broke")
        self.assertIn("向量模型连续 4 轮调不通：余额不足", self.start("s2"))
        self.sync()
        self.assertNotIn("向量模型连续", self.start("s3"))

    def test_a_config_that_lost_its_api_keeps_the_vectors(self) -> None:
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- 图书馆拆迁后改图纸\n")
        self.memoryctl("index")
        self.write_config()
        self.memoryctl("index")
        self.write_config(embedding=True)
        self.model.calls.clear()
        self.assertIn("vectors=synced", self.memoryctl("index").stdout)
        self.assertEqual([call for call in self.calls() if call["path"] == "/embeddings"], [])

    def test_a_message_brings_up_a_topic_todo_by_meaning(self) -> None:
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- [话题 上线] 图书馆拆迁后改图纸并校核承重\n")
        self.memoryctl("index")
        close = self.hook("prompt-submit", {"session_id": "s1", "cwd": str(self.project_dir), "prompt": "图书馆拆迁后要改图纸并校核承重了"})
        self.assertIn("[话题待办]", close)
        far = self.hook("prompt-submit", {"session_id": "s2", "cwd": str(self.project_dir), "prompt": "帮我看看今天的天气预报怎么样呢"})
        self.assertNotIn("[话题待办]", far)

    def test_a_model_of_one_fixed_size_gets_no_size_in_the_request(self) -> None:
        self.memoryctl("index")
        self.assertEqual(self.calls()[0]["body"]["dimensions"], 64)
        self.write_config(embedding=True, dimensions=0)
        self.model.calls.clear()
        self.memoryctl("index")
        self.assertNotIn("dimensions", self.calls()[0]["body"])


class PointerTest(HostSessionsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.write_config(embedding=True, threshold=1.0)
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n")
        self.close = self.claude_session(["图书馆的大门开在东侧还是西侧"])
        self.claude_session(["帮我看今天下午的天气预报好不好"])
        self.claude_session(["晚饭吃什么比较合适呢大家说说"])
        self.sync()

    def prompt(self, text: str, session: str = "now") -> str:
        return self.context(self.hook("prompt-submit", {"session_id": session, "cwd": str(self.project_dir), "prompt": text}))

    def test_a_message_points_at_the_turn_it_is_close_to_and_can_be_expanded(self) -> None:
        output = self.prompt("图书馆的大门开在东侧还是西侧呢")
        self.assertIn("[记忆指针]", output)
        self.assertIn("[2026-10-05] 用户：图书馆的大门", output)
        self.assertIn(f"--session {self.close.stem[-8:]}", output)
        self.assertEqual(self.prompt("图书馆的大门开在东侧还是西侧呢"), "")  # not twice in one session

        found = self.memoryctl("retrieve", "大门", "--session", self.close.stem[-8:], "--json", session="now")
        self.assertEqual([row["session"] for row in json.loads(found.stdout)["chunks"]], [f"claude:{self.close.stem}"])
        self.start("now")  # weeks are counted by the sessions opened in them
        stats = self.memoryctl("stats").stdout
        self.assertIn("expanded=1", stats)
        self.assertIn("周一起", stats)

    def test_a_pointer_shows_the_stretch_the_message_shares_words_with(self) -> None:
        handover = "请读取指导目录的合同并严格执行；以其中用户原始需求为最终目标，合同其余内容作为事实、边界与验收参考；完成授权范围内的任务后，带提交号与证据交回指导审查"
        chunk = f"（接）用户：{handover}\n助手：先看了合同。图书馆的大门改到东侧，西侧留消防通道。\n其他照旧"
        self.assertEqual(memory_index.passage(chunk, "图书馆的大门开在哪一侧"), "图书馆的大门改到东侧，西侧留消防通道。 其他照旧")
        # Nothing shared, or one word by chance: the turn's question, as before.
        for message in ("今天下午天气怎么样", "消防演习怎么安排"):
            self.assertTrue(memory_index.passage(chunk, message).startswith("用户：请读取指导目录"))
        # Addresses are cut to what tells something, and a link's own punctuation starts no stretch.
        linked = '用户：@"D:\\下载\\资料\\图书馆图纸.pdf" https://example.com/a/b?x=1&y=2 这帖子说的大门位置对吗'
        self.assertEqual(memory_index.passage(linked, "example.com 那个帖子的大门位置"),
                         '用户：@"图书馆图纸.pdf" example.com/… 这帖子说的大门位置对吗')
        prose = '看[图纸](https://example.com/a)大门在东侧，另见 https://example.org?token=1 和 @"D:\\我的 资料\\总图 终版.dwg"'
        self.assertEqual(memory_index.passage(prose, "------ 大门"), '看[图纸](example.com/…)大门在东侧，另见 example.org/… 和 @"总图 终版.dwg"')

    def test_a_session_is_not_pointed_at_from_inside_itself(self) -> None:
        self.assertNotIn(self.close.stem[-8:], self.prompt("图书馆的大门开在东侧还是西侧呢", session=self.close.stem))

    def test_antigravity_side_thread_excludes_its_parent_from_pointers(self) -> None:
        parent, _ = self.antigravity_conversation([
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-10-05T08:00:00Z",
             "content": "<USER_REQUEST>玄武湖边的老水厂什么时候拆迁</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-10-05T08:00:05Z", "content": "明年三月动工"},
        ], workspace=self.project_dir)
        other, _ = self.antigravity_conversation([
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-10-05T09:00:00Z",
             "content": "<USER_REQUEST>玄武湖边的老水厂拆迁怎么赔偿</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-10-05T09:00:05Z", "content": "按面积补偿"},
        ], workspace=self.project_dir)
        side, _ = self.antigravity_side_thread([], parent=parent)
        self.sync()
        output = self.context(self.hook("prompt-submit", {
            "conversationId": side, "workspacePaths": [str(self.project_dir)],
            "invocationNum": 0, "lastUserInput": "玄武湖边的老水厂什么时候拆迁",
        }, actor="antigravity"))
        self.assertNotIn(parent[-8:], output)
        self.assertIn(other[-8:], output)

    def test_a_session_pointed_at_from_many_and_opened_by_none_is_no_pointer(self) -> None:
        target = f"claude:{self.close.stem}"
        with contextlib.closing(sqlite3.connect(self.root / "state" / "state.sqlite")) as state:
            state.executemany("INSERT INTO events VALUES (?, 'pointer', ?, '2026-10-05T08:00:00+00:00')",
                              [(f"claude:other{number}", target) for number in range(5)])
            state.commit()
        self.assertNotIn(self.close.stem[-8:], self.prompt("图书馆的大门开在东侧还是西侧呢"))
        with contextlib.closing(sqlite3.connect(self.root / "state" / "state.sqlite")) as state:
            state.execute("INSERT INTO events VALUES ('claude:other0', 'expanded', ?, '2026-10-05T08:00:00+00:00')", (target,))
            state.commit()
        self.assertIn(self.close.stem[-8:], self.prompt("图书馆的大门开在东侧还是西侧呢", session="later"))

    def test_an_interruption_is_no_message(self) -> None:
        self.assertEqual(self.prompt("[Request interrupted by user for tool use]"), "")


class RawArchiveTest(HostSessionsTestCase):
    def tool_session(self) -> Path:
        """A session that ran one command that failed, with a compaction summary and a host notice in it."""
        path = self.claude_session(["修登录超时的根因"])
        records = [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t1", "name": "PowerShell", "input": {"command": "cd D:/work && npm run deploy-alpha"}},
                {"type": "tool_use", "id": "t2", "name": "Write", "input": {"file_path": "D:/work/login.py", "content": "写入的文件正文"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "EADDRINUSE 端口占用"},
                                                     {"type": "tool_result", "tool_use_id": "t2", "content": "成功的工具输出"}]}},
            {"type": "user", "isCompactSummary": True, "message": {"content": "压缩摘要的正文"}},
            {"type": "user", "message": {"content": "<task-notification>子代理的通知</task-notification>"}},
            {"type": "user", "message": {"content": "<pasted_content id=\"ab\">密码：hunter2hunter2</pasted_content>"}},
        ]
        with path.open("a", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        return path

    def archived(self, path: Path) -> str:
        return (self.root / "state" / "archive" / "claude" / f"{path.stem}.jsonl").read_text(encoding="utf-8")

    def raw(self, query: str, *args: str) -> dict:
        result = self.memoryctl("retrieve", query, "--json", *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_archive_keeps_the_conversation_and_outlives_the_transcript(self) -> None:
        path = self.tool_session()
        self.sync()
        text = self.archived(path)
        for kept in ("修登录超时的根因", "已修登录超时的根因", "npm run deploy-alpha", "EADDRINUSE 端口占用", "密码：hunter2hunter2"):
            self.assertIn(kept, text)
        for dropped in ("注入", "写入的文件正文", "成功的工具输出", "压缩摘要的正文", "子代理的通知", "pasted_content"):
            self.assertNotIn(dropped, text)

        path.unlink()
        self.sync()
        self.assertIn("修登录超时的根因", self.archived(path))
        found = self.raw("登录超时")["chunks"][0]
        self.assertIn("修登录超时的根因", found["text"])
        self.assertEqual((found["project_id"], found["day"]), ("alpha", "2026-10-05"))
        self.assertIn("EADDRINUSE", self.raw("EADDRINUSE")["chunks"][0]["text"])
        self.assertEqual(self.raw("登录超时", "--project-id", "unassigned")["chunks"], [])
        self.assertEqual(self.raw("2026年9月的登录超时")["chunks"], [])

    def test_vault_changes_left_uncommitted_for_a_run_are_reported(self) -> None:
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- 手改没提交。\n")
        self.sync()
        self.assertNotIn("没提交的改动", self.start("s1"))  # a save may be under way
        self.sync()
        self.assertIn("没提交的改动：项目/alpha/现状.md", self.start("s2"))

    def test_a_crashed_run_is_journaled_and_alerted(self) -> None:
        import memory_config
        import memory_raw
        import memory_sync
        with patch.dict(os.environ, {"AGENT_MEMORY_CONFIG": str(self.config)}), \
                patch.object(memory_raw, "archive", side_effect=KeyError("坏了")):
            memory_config.load.cache_clear()
            self.addCleanup(memory_config.load.cache_clear)
            with self.assertRaises(KeyError):
                memory_sync.run()
        crashed = json.loads((self.root / "state" / "logs" / "sync.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(crashed["status"], "crashed")
        self.assertIn("KeyError", crashed["traceback"])
        self.assertIn("后台存档这轮出错停下了", self.start("s1"))

    def test_the_daily_backup_restores_and_its_failure_is_reported(self) -> None:
        path = self.claude_session(["备份前存下的话"])
        target = self.root / "备份"
        text = self.config.read_text(encoding="utf-8")  # top-level keys go before the tables
        self.config.write_text(f'backup_root = "{target.as_posix()}"\n' + text, encoding="utf-8")
        self.assertIn("backup", json.loads(self.memoryctl("sync", "--json").stdout))
        package = target / "agent-memory-backup.zip"
        with zipfile.ZipFile(package) as packed:
            names = packed.namelist()
            self.assertIn(f"archive/claude/{path.stem}.jsonl", names)
            self.assertNotIn("agent-memory.toml", " ".join(names))
            packed.extractall(self.root / "restored")
        clone = self.root / "restored" / "vault"
        subprocess.run(["git", "clone", "-q", str(self.root / "restored" / "vault.bundle"), str(clone)], check=True, capture_output=True)
        self.assertEqual((clone / "项目/alpha/现状.md").read_text(encoding="utf-8"), self.read("项目/alpha/现状.md"))
        with contextlib.closing(sqlite3.connect(self.root / "restored" / "state.sqlite")) as restored:
            self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")

        stamp = package.stat().st_mtime_ns
        self.assertNotIn("backup", json.loads(self.memoryctl("sync", "--json").stdout))  # once a day
        self.assertEqual(package.stat().st_mtime_ns, stamp)

        target_file = self.root / "被占用"
        target_file.write_text("", encoding="utf-8")
        self.config.write_text(f'backup_root = "{(target_file / "sub").as_posix()}"\n' + text, encoding="utf-8")
        with contextlib.closing(sqlite3.connect(self.root / "state" / "state.sqlite")) as state:
            state.execute("UPDATE settings SET value='0' WHERE key='backup:last'")
            state.commit()
        self.assertEqual(json.loads(self.memoryctl("sync", "--json").stdout)["backup"], "failed")
        self.assertIn("小时没成功", self.start("s1"))

    def test_a_pruned_transcript_does_not_shrink_the_archive(self) -> None:
        path = self.claude_session(["加重试", "补超时"])
        self.sync()
        path.write_text("", encoding="utf-8")
        self.append_claude(path, ["补超时"], self.project_dir)
        self.sync()
        self.assertIn("加重试", self.archived(path))
        self.append_claude(path, ["补日志", "改重试"], self.project_dir)
        self.sync()
        users = [entry["text"] for line in self.archived(path).splitlines()
                 if (entry := json.loads(line)).get("kind") == "用户"]
        self.assertEqual(users, ["加重试", "补超时", "补日志", "改重试"])

    def test_archive_integrity_reports_damage_without_refreshing_the_index(self) -> None:
        source = self.claude_session(["先进入索引的会话"])
        self.sync()
        directory = self.root / "state" / "archive" / "claude"
        missing = directory / f"{source.stem}.jsonl"
        pending = directory / "pending.jsonl"
        pending.write_text(missing.read_text(encoding="utf-8").replace(f"claude:{source.stem}", "claude:pending"), encoding="utf-8")
        missing.unlink()
        corrupt = directory / "corrupt.jsonl"
        corrupt.write_text("{未完", encoding="utf-8")

        def check():
            result = self.memoryctl("archive-integrity")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout)

        report = check()
        self.assertEqual((report["files"], report["indexed"]), (2, 1))
        self.assertEqual({issue["session"]: issue["kind"] for issue in report["issues"]}, {
            f"claude:{source.stem}": "missing", "claude:pending": "unindexed", "claude:corrupt": "unreadable"})
        self.assertEqual(check(), report)

    def test_rollback_leaves_dirty_files_in_place(self) -> None:
        rel = "项目/alpha/现状.md"
        self.write(rel, "# 阿尔法：现状\n\n- 已提交的改动\n")
        self.assertEqual(self.memoryctl("save", "--file", rel).returncode, 0)
        plan = json.loads(self.memoryctl("rollback", "alpha", "--dry-run", "--json").stdout)
        dirty = "# 阿尔法：现状\n\n- 尚未提交的改动\n"
        self.write(rel, dirty)
        self.assertEqual(self.memoryctl("rollback", "alpha", "--expect", plan["token"]).returncode, 3)
        self.assertEqual(self.read(rel), dirty)

    def test_excluding_a_directory_and_deleting_a_session_take_it_out(self) -> None:
        kept = self.claude_session(["修登录超时"])
        scratch = self.claude_session(["试一下登录超时"], cwd=self.excluded_dir)
        self.sync()
        self.assertEqual(len(self.raw("登录超时")["chunks"]), 2)
        excluded = self.memoryctl("exclude", str(self.excluded_dir))
        self.assertEqual(excluded.returncode, 0, excluded.stdout + excluded.stderr)
        self.assertFalse((self.root / "state" / "archive" / "claude" / f"{scratch.stem}.jsonl").exists())
        [found] = self.raw("登录超时")["chunks"]
        self.assertIn("修登录超时", found["text"])

        deleted = self.memoryctl("delete-archive", kept.stem[-8:])
        self.assertEqual(deleted.returncode, 0, deleted.stdout + deleted.stderr)
        self.assertEqual(self.raw("登录超时")["chunks"], [])
        self.sync()  # the transcript did not change, so it does not come back
        self.assertEqual(self.raw("登录超时")["chunks"], [])

    def test_a_long_turn_keeps_its_question_in_every_window(self) -> None:
        path = self.claude_session(["为什么连不上"])
        self.append_claude(path, [], self.project_dir)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "很长的分析" * 400 + "防火墙拦了"}]}},
                                    ensure_ascii=False, separators=(",", ":")) + "\n")
        self.sync()
        [found] = self.raw("防火墙拦了")["chunks"][:1]
        self.assertIn("（接）用户：为什么连不上", found["text"])

    def test_the_rerank_api_orders_the_candidates_and_its_failure_costs_only_the_order(self) -> None:
        self.claude_session(["登录超时的甲方案", "登录超时的最相关方案", "登录超时的丙方案"])
        self.sync()
        self.write_config(rerank=True)
        found = self.raw("登录超时", "--limit", "2")
        self.assertTrue(found["reranked"])
        self.assertEqual(len(found["chunks"]), 2)
        self.assertIn("最相关", found["chunks"][0]["text"])
        self.assertEqual(self.calls()[-1]["auth"], "Bearer rerank-key")
        self.model.mode = "fail"
        fallback = self.raw("登录超时", "--limit", "2")
        self.assertFalse(fallback["reranked"])
        self.assertEqual(len(fallback["chunks"]), 2)
        self.model.mode = "broke"
        self.raw("登录超时")
        self.sync(mode="broke")
        self.assertNotIn("重排模型最近", self.start("s1"))
        self.raw("登录超时")
        self.sync(mode="broke")
        self.assertIn("重排模型最近 3 次检索都调不通：余额不足", self.start("s2"))
        self.model.mode = ""
        self.raw("登录超时")
        self.sync()
        self.assertNotIn("重排模型最近", self.start("s3"))

    def test_codex_errors_and_quick_json_sync(self) -> None:
        session_id = str(uuid.uuid4())
        path = self.codex_home / "sessions/2026/10/06" / f"rollout-2026-10-06T08-00-00-{session_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        records = [
            {"type": "session_meta", "payload": {"id": session_id, "cwd": str(self.project_dir), "timestamp": "2026-10-06T08:00:00Z"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>宿主注入</environment_context>"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<div>跑构建</div>"}]}},
            {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": "npm run build"}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "c1", "output": [
                {"type": "input_text", "text": "Script completed\nWall time 0.5 seconds\nOutput:\n"},
                {"type": "input_text", "text": json.dumps({"exit_code": 1, "output": "TS2304: Cannot find name foo"})},
            ]}},
            {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "c2", "name": "exec", "input": "bad syntax"}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "c2", "output": [
                {"type": "input_text", "text": "Script failed\nWall time 0.0 seconds\nOutput:\n\nScript error:\nSyntaxError: unexpected"},
            ]}},
            {"type": "response_item", "payload": {"type": "function_call", "call_id": "c3", "name": "shell_command", "arguments": json.dumps({"command": "pytest"})}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c3", "output": "Exit code: 2\nAssertionError: broken"}},
            {"type": "response_item", "payload": {"type": "function_call", "call_id": "c4", "name": "shell_command", "arguments": json.dumps({"command": "echo ok"})}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c4", "output": "Exit code: 0\nok"}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "查到错了"}]}},
        ]
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records), encoding="utf-8")
        quick = self.memoryctl("sync", "--quick", "--json")
        self.assertEqual(quick.returncode, 0, quick.stdout + quick.stderr)
        report = json.loads(quick.stdout)
        self.assertEqual((report["status"], report["archived"]), ("ok", 1))
        entries = json.loads(self.memoryctl("show-session", session_id[-8:]).stdout)["entries"]
        self.assertEqual([e["text"] for e in entries if e["kind"] == "用户"], ["<div>跑构建</div>"])
        errors = [e["text"] for e in entries if e["kind"] == "报错"]
        self.assertEqual(len(errors), 3)
        self.assertTrue(any("TS2304" in e for e in errors))
        self.assertTrue(any("SyntaxError" in e for e in errors))
        self.assertTrue(any("AssertionError" in e for e in errors))

    def test_rollback_restores_session_saves_forgets_archive_and_skips_unarchived_transcript(self) -> None:
        self.start("good0001")
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n## 环境事实\n\n- 正常状态。\n")
        self.assertEqual(self.memoryctl("save", "--file", "项目/alpha/现状.md", session="good0001").returncode, 0)

        # Archived bad session that saved twice in a row.
        bad_path = self.claude_session(["错误任务第一句", "错误任务第二句"])
        bad_id = bad_path.stem
        self.start(bad_id)
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n## 环境事实\n\n- 错误判断1。\n")
        self.assertEqual(self.memoryctl("save", "--file", "项目/alpha/现状.md", session=bad_id).returncode, 0)
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n## 环境事实\n\n- 错误判断2。\n")
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- 放弃这个方案\n")
        self.assertEqual(self.memoryctl("save", "--file", "项目/alpha/现状.md", "--file", "项目/alpha/待办.md", session=bad_id).returncode, 0)
        self.sync()

        preview = json.loads(self.memoryctl("rollback", "alpha", "--dry-run", "--json").stdout)
        self.assertTrue(preview["can_rollback"])
        self.assertEqual(preview["session"]["session"], f"claude:{bad_id}")
        self.assertTrue(preview["session"]["archived"])
        self.assertEqual(preview["session"]["turns"], 2)
        self.assertEqual(len(preview["files"]), 2)

        done = json.loads(self.memoryctl("rollback", "alpha", "--json").stdout)
        self.assertEqual(done["forgotten_session"], f"claude:{bad_id}")
        self.assertIn("正常状态", self.read("项目/alpha/现状.md"))
        self.assertNotIn("放弃这个方案", self.read("项目/alpha/待办.md"))
        self.assertEqual(self.raw("错误任务")["chunks"], [])
        self.sync()
        self.assertEqual(self.raw("错误任务")["chunks"], [])

        # Rolling back again immediately is refused.
        again = json.loads(self.memoryctl("rollback", "alpha", "--dry-run", "--json").stdout)
        self.assertFalse(again["can_rollback"])
        self.assertIn("已是回滚", again["reason"])

        # Unarchived bad session (<15 min): rollback marks its transcript seen so sync will not archive it later.
        fresh_path = self.claude_session(["未满十五分钟的错误会话"])
        fresh_id = fresh_path.stem
        self.start(fresh_id)
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n## 环境事实\n\n- 刚写的错误。\n")
        self.assertEqual(self.memoryctl("save", "--file", "项目/alpha/现状.md", session=fresh_id).returncode, 0)
        fresh_preview = json.loads(self.memoryctl("rollback", "alpha", "--dry-run", "--json").stdout)
        self.assertTrue(fresh_preview["can_rollback"])
        self.assertFalse(fresh_preview["session"]["archived"])
        self.assertEqual(self.memoryctl("rollback", "alpha", "--json").returncode, 0)
        self.sync()
        self.assertEqual(self.raw("未满十五分钟")["chunks"], [])


if __name__ == "__main__":
    unittest.main()

"""SessionStart brief, 话题 待办 on UserPromptSubmit, and the Stop nudge."""
from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys
import time
import unittest

from _env import SCRIPTS, MemoryTestCase

TODOS = (
    "# 阿尔法：待办\n\n"
    "- 补重试\n"
    "- [起始日 2020-01-01] 续费域名\n"
    "- [起始日 2999-01-01] 远期复查\n"
    "- [话题 部署、上线、ci] 上线前跑冒烟\n"
)


class BriefTest(MemoryTestCase):
    def test_dsh_child_is_skipped_before_its_log_exists(self) -> None:
        payload = {"session_id": "64859cf2-0054-403b-9ff5-a2baf5a36267", "delegation_depth": 1,
                   "cwd": str(self.project_dir), "prompt": "准备上线"}
        self.write("项目/alpha/待办.md", TODOS)
        for event in ("session-start", "prompt-submit", "stop"):
            self.assertEqual(self.hook(event, payload, actor="dsh"), "")
        self.assertIn("本项目第 1 次会话", self.start("real-parent"))

    def test_codex_task_handed_over_by_another_host_is_skipped(self) -> None:
        log = self.root / "rollout-delegated.jsonl"
        log.write_text(json.dumps({"type": "session_meta", "payload": {"thread_source": "codex-delegate"}}), encoding="utf-8")
        payload = {"session_id": "delegated", "transcript_path": str(log), "cwd": str(self.project_dir), "prompt": "准备上线"}
        self.write("项目/alpha/待办.md", TODOS)
        for event in ("session-start", "prompt-submit", "stop"):
            self.assertEqual(self.hook(event, payload, actor="codex"), "")
        log.write_text(json.dumps({"type": "session_meta", "payload": {"thread_source": "user"}}), encoding="utf-8")
        self.assertIn("本项目第 1 次会话", self.open_session(payload, actor="codex"))

    def test_delegated_antigravity_cli_session_is_skipped_by_env(self) -> None:
        payload = {"conversationId": "cli-delegated", "cwd": str(self.project_dir), "invocationNum": 0, "lastUserInput": "准备上线"}
        self.write("项目/alpha/待办.md", TODOS)
        for event in ("session-start", "prompt-submit", "stop"):
            self.assertEqual(self.hook(event, payload, actor="antigravity", env={"AGENT_MEMORY_SUBAGENT": "1"}), "")
            last = json.loads((self.root / "state/logs/hooks.jsonl").read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual((last["event"], last.get("skip")), (event, "subagent"))
        self.assertIn("本项目第 1 次会话", self.open_session(payload, actor="antigravity"))

    def test_dsh_empty_user_prompt_does_not_query_memory(self) -> None:
        self.hook("prompt-submit", {"session_id": "parent", "prompt": "", "cwd": str(self.project_dir)}, actor="dsh")
        last = json.loads((self.root / "state/logs/hooks.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertNotIn("pointers", last)

    def test_brief_injects_state_and_todos_due_now(self) -> None:
        self.write("项目/alpha/待办.md", TODOS)
        first = self.start("s1")
        self.assertIn("本项目第 1 次会话", first)
        self.assertIn("接口已经接好，缺重试。", first)
        self.assertNotIn("# 阿尔法：现状", first)
        self.assertIn(f"已用 {len(self.read('项目/alpha/现状.md').encode('utf-8'))}/1536 字节", first)
        self.assertIn("- 补重试", first)
        self.assertIn("续费域名", first)
        for hidden in ("远期复查", "上线前跑冒烟"):
            self.assertNotIn(hidden, first)
        self.assertIn("另有 2 条未到时机", first)
        self.assertIn("问用户要不要做", first)

        second = self.start("s2")
        self.assertIn("本项目第 2 次会话", second)
        # A resumed session keeps its number.
        self.assertIn("本项目第 1 次会话", self.start("s1"))

    def test_a_project_session_sees_the_machine_facts_of_unassigned(self) -> None:
        self.write("无归属/现状.md", "# 无归属：现状\n\n## 环境事实\n\n- 有线网卡坏了。修好后重新启用端口。\n\n## 正在做\n\n- 整理下载目录\n")
        brief = self.start("s1")
        self.assertIn("整机环境事实", brief)
        self.assertIn("- 有线网卡坏了。…", brief)
        self.assertNotIn("整理下载目录", brief)
        unassigned = self.start("s2", cwd=self.root)
        self.assertNotIn("整机环境事实", unassigned)
        self.assertIn("整理下载目录", unassigned)

    def test_brief_has_no_todo_block_when_nothing_is_due(self) -> None:
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- [起始日 2999-01-01] 很久以后复查\n")
        brief = self.start("s1")
        self.assertIn("接口已经接好，缺重试。", brief)
        self.assertNotIn("待办（", brief)

    def test_todos_are_asked_about_ten_days_past_their_date_or_their_note(self) -> None:
        today = dt.date.today()
        ago = lambda days: (today - dt.timedelta(days=days)).isoformat()
        self.write("项目/alpha/待办.md", (
            "# 阿尔法：待办\n\n"
            f"- 新写的（记于 {ago(10)}）\n"
            f"- 没条件的旧事（记于 {ago(11)}）\n"
            f"- [话题 部署] 话题的旧事（记于 {ago(30)}）\n"
            f"- [话题 上线] 话题的新事（记于 {ago(3)}）\n"
            f"- [起始日 {ago(10)}] 刚到日子（记于 {ago(60)}）\n"
            f"- [起始日 {ago(11)}] 过了日子（记于 {ago(60)}）\n"
            f"- [起始日 {ago(30)}] 用户刚说还要（记于 {ago(1)}）\n"
            f"- [起始日 {(today + dt.timedelta(days=30)).isoformat()}] 还没到（记于 {ago(60)}）\n"
        ))
        brief = self.start("s1")
        due, overdue = brief.split("久放的待办")
        for item in ("没条件的旧事", "过了日子"):
            self.assertIn(item, overdue)
        for item in ("新写的", "刚到日子", "用户刚说还要"):
            self.assertIn(item, due)
            self.assertNotIn(item, overdue)
        for hidden in ("话题的旧事", "话题的新事", "还没到"):
            self.assertNotIn(hidden, brief)
        self.assertIn("另有 3 条未到时机", due)
        self.assertIn("改成今天", overdue)

    def test_brief_says_when_the_project_moved_on_after_its_state_was_written(self) -> None:
        self.assertNotIn("写于", self.start("s1"))
        def git(*args: str) -> None:
            subprocess.run(["git", "-C", str(self.project_dir), *args], check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "before")
        time.sleep(1.1)  # commit times have whole seconds, and --since counts the same second as after
        written = self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- 改了。\n")
        self.assertEqual(self.memoryctl("save", "--file", str(written), session="s1").returncode, 0)
        time.sleep(1.1)
        self.assertNotIn("次提交", self.start("s2"))
        (self.project_dir / "code.txt").write_text("改动", encoding="utf-8")
        git("add", "code.txt")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "after")
        self.assertIn("之后项目仓库有 1 次提交", self.start("s3"))
        # Renewing a verification date without changing body text must not clear the repo-drift reminder.
        time.sleep(1.1)
        renewed = self.read("项目/alpha/现状.md").replace(dt.date.today().isoformat(), "2026-01-02")
        self.write("项目/alpha/现状.md", renewed)
        self.assertEqual(self.memoryctl("save", "--file", "项目/alpha/现状.md", session="s3").returncode, 0)
        self.assertIn("之后项目仓库有 1 次提交", self.start("s4"))

    def test_brief_flags_stale_state_items_and_isolates_unassigned_facts(self) -> None:
        today = dt.date.today()

        def ago(days: int) -> str:
            return (today - dt.timedelta(days=days)).isoformat()

        self.write("项目/alpha/现状.md", (
            "# 阿尔法：现状\n\n"
            "## 环境事实\n\n"
            f"- 六天前事实（核于 {ago(6)}）\n"
            f"- 七天前事实（核于 {ago(7)}）\n\n"
            "## 正在做\n\n"
            f"- 两天前进度（核于 {ago(2)}）\n"
            f"- 三天前进度（核于 {ago(3)}）\n"
        ))
        self.write("无归属/现状.md", (
            "# 无归属：现状\n\n"
            "## 环境事实\n\n"
            f"- 单句整机事实。（核于 {ago(10)}）\n"
            f"- 无句号整机事实（核于 {ago(10)}）\n"
            f"- 两句整机事实。后半句细节。（核于 {ago(2)}）\n"
        ))
        old = {**self.env, "GIT_AUTHOR_DATE": "2020-01-02T00:00:00", "GIT_COMMITTER_DATE": "2020-01-02T00:00:00"}
        for args in (["add", "-A"], ["commit", "-qm", "old"]):
            subprocess.run(["git", "-C", str(self.vault), *args], check=True, capture_output=True, env=old)

        brief = self.start("s1")
        self.assertNotIn("；写于 01-02", brief)
        _, reminders = brief.split("久未更新的「正在做」", 1)
        doing_block, facts = reminders.split("较久未核对的「环境事实」", 1)
        fact_block, machine_block = facts.split("整机环境事实", 1)
        self.assertIn("与本次无关的直接忽略", fact_block)
        self.assertIn("能查明的严禁问用户", fact_block)
        self.assertNotIn("汇报末尾列出", fact_block)
        self.assertIn("三天前进度", doing_block)
        self.assertNotIn("两天前进度", doing_block)
        self.assertIn("七天前事实", fact_block)
        self.assertNotIn("六天前事实", fact_block)
        # Project sessions see clean first-sentence machine facts without stamps or unassigned stale reminders.
        self.assertIn("- 单句整机事实。\n", machine_block)
        self.assertNotIn("单句整机事实。…", machine_block)
        self.assertIn("- 无句号整机事实\n", machine_block)
        self.assertIn("- 两句整机事实。…", machine_block)
        self.assertNotIn("核于", machine_block)
        self.assertNotIn("单句整机事实", fact_block)

        # Unassigned sessions surface stale machine facts in full while keeping the summary one-sentence.
        unassigned = self.start("s2", cwd=self.root)
        summary, stale = unassigned.split("较久未核对的「环境事实」")
        self.assertIn("- 两句整机事实。…", summary)
        self.assertNotIn("后半句细节", summary)
        self.assertNotIn("核于", summary)
        self.assertIn(f"- 单句整机事实。（核于 {ago(10)}）", stale)
        self.assertIn(f"- 无句号整机事实（核于 {ago(10)}）", stale)
        self.assertNotIn("两句整机事实", stale)

    def test_unwritable_state_is_reported_on_stderr_without_failing_the_host(self) -> None:
        state_root = self.root / "state"
        if state_root.exists():
            shutil.rmtree(state_root)
        state_root.write_text("not a directory", encoding="utf-8")
        result = self.run_script("memory_hooks.py", ["session-start", "--actor", "claude"],
                                 stdin=json.dumps({"session_id": "s1", "cwd": str(self.project_dir)}))
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertIn("agent-memory session-start", result.stderr)

    def test_unreadable_config_is_reported_on_stderr_without_failing_the_host(self) -> None:
        payload = json.dumps({"session_id": "s1", "cwd": str(self.project_dir), "prompt": "好"})
        for break_config in (lambda: self.config.write_text("memory_root = [", encoding="utf-8"), self.config.unlink):
            break_config()
            for event in ("session-start", "prompt-submit", "stop"):
                result = self.run_script("memory_hooks.py", [event, "--actor", "claude"], stdin=payload)
                self.assertEqual((result.returncode, result.stdout), (0, ""))
                self.assertEqual(result.stderr.count("\n"), 1, result.stderr)
                self.assertIn(f"agent-memory {event}", result.stderr)

    def test_unwritable_journal_is_reported_with_the_state_root(self) -> None:
        self.start("s1")
        logs = self.root / "state" / "logs"
        shutil.rmtree(logs)
        logs.write_text("not a directory", encoding="utf-8")
        result = self.run_script("memory_hooks.py", ["session-start", "--actor", "claude"],
                                 stdin=json.dumps({"session_id": "s1", "cwd": str(self.project_dir)}))
        self.assertEqual(result.returncode, 0)
        self.assertIn("本项目第 1 次会话", self.context(result.stdout))
        self.assertIn("cannot write the hook journal under", result.stderr)
        self.assertIn("state", result.stderr)

    def test_hooks_running_at_once_leave_whole_journal_lines(self) -> None:
        stdin = json.dumps({"session_id": "s1", "cwd": str(self.project_dir)})
        command = [sys.executable, "-X", "utf8", str(SCRIPTS / "memory_hooks.py"), "session-start", "--actor", "codex"]
        processes = [subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, env=self.env) for _ in range(12)]
        for process in processes:
            process.communicate(stdin.encode("utf-8"))
        lines = (self.root / "state/logs/hooks.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["event"] for line in lines], ["session-start"] * 12)

    def test_a_project_owns_each_listed_path_but_not_one_its_duties_mention(self) -> None:
        second, mentioned = self.root / "work" / "beta", self.root / "work" / "gamma"
        self.write("项目/README.md", self.read("项目/README.md").replace(
            f"| {self.project_dir} | 测试项目 |", f"| {self.project_dir}；{second} | 测试项目，备份到 {mentioned} |"))
        self.assertIn("阿尔法（alpha）", self.start("s1", cwd=second))
        self.assertIn("无归属（unassigned）", self.start("s2", cwd=mentioned))

    def test_unregistered_formal_project_prompts_once_and_skips_plain_or_parent_dirs(self) -> None:
        # Plain folder without markers gets no prompt.
        plain = self.root / "plain"
        plain.mkdir()
        self.assertNotIn("[新项目引导]", self.start("s-plain", cwd=plain))
        # Parent directory containing an existing project (even if it had a marker) gets no prompt.
        (self.root / "work" / "package.json").write_text("{}", encoding="utf-8")
        self.assertNotIn("[新项目引导]", self.start("s-parent", cwd=self.root / "work"))
        # Opening inside a subdirectory of an unregistered Git repo prompts for the repo root once.
        repo = self.root / "new-repo"
        sub = repo / "src"
        (repo / ".git").mkdir(parents=True)
        sub.mkdir(parents=True)
        first = self.start("s-repo-1", cwd=sub)
        self.assertIn("[新项目引导]", first)
        self.assertIn(f'--dir "{repo}"', first)
        self.assertIn(f'exclude "{repo}"', first)
        self.assertNotIn("[新项目引导]", self.start("s-repo-2", cwd=repo))
        # A non-Git directory with a project manifest also prompts once.
        node_app = self.root / "node app"
        node_app.mkdir()
        (node_app / "package.json").write_text("{}", encoding="utf-8")
        self.assertIn(f'--dir "{node_app}"', self.start("s-node-1", cwd=node_app))
        self.assertNotIn("[新项目引导]", self.start("s-node-2", cwd=node_app))

    def test_unmatched_directory_gets_the_unassigned_brief(self) -> None:
        brief = self.start("s1", cwd=self.root)
        self.assertIn("无归属（unassigned）", brief)
        # 无归属 gathers unrelated odds and ends: only each item's first sentence, the rest on demand.
        self.assertIn("- 代理变量是为 Codex 设的。…", brief)
        self.assertNotIn("用完要删", brief)
        # The command runs as written in PowerShell, Bash and cmd alike.
        self.assertRegex(brief, r'全文：[^\s"&\\]+/memoryctl\.cmd --actor claude show "无归属/现状\.md"')

    def test_excluded_directory_gets_nothing(self) -> None:
        self.memoryctl("exclude", str(self.excluded_dir))
        payload = {"session_id": "s1", "cwd": str(self.excluded_dir / "sub")}
        self.assertEqual(self.hook("session-start", payload), "")
        self.assertEqual(self.hook("prompt-submit", {**payload, "prompt": "代理"}), "")

    def test_topic_todo_is_injected_once_when_the_message_mentions_it(self) -> None:
        self.write("项目/alpha/待办.md", TODOS)
        self.start("s1")
        payload = {"session_id": "s1", "cwd": str(self.project_dir)}
        self.assertEqual(self.hook("prompt-submit", {**payload, "prompt": "看看日志"}), "")
        self.assertEqual(self.hook("prompt-submit", {**payload, "prompt": "看看 decision 日志"}), "")  # ci inside a word
        notice = "<task-notification>\n<summary>上线脚本跑完了</summary>\n</task-notification>"
        self.assertEqual(self.hook("prompt-submit", {**payload, "prompt": notice}), "")
        nudge = "记忆补写：本会话自上次写记忆以来上下文已增长，准备上线前更新现状"
        self.assertEqual(self.hook("prompt-submit", {**payload, "prompt": nudge}), "")
        injected = self.context(self.hook("prompt-submit", {**payload, "prompt": "准备上线了"}))
        self.assertIn("上线前跑冒烟", injected)
        self.assertEqual(self.hook("prompt-submit", {**payload, "prompt": "继续上线"}), "")


class IncognitoTest(MemoryTestCase):
    def test_incognito_word_as_first_message_keeps_the_session_out_of_memory(self) -> None:
        self.write("项目/alpha/待办.md", TODOS)
        payload = {"session_id": "secret", "cwd": str(self.project_dir)}
        self.assertEqual(self.hook("session-start", payload), "")
        rejected = json.loads(self.hook("prompt-submit", {**payload, "prompt": " 无痕\n"}))
        self.assertEqual(rejected["decision"], "block")
        self.assertIn("无痕", rejected["reason"])
        note = self.context(self.hook("prompt-submit", {**payload, "prompt": "准备上线了"}))
        self.assertIn("[无痕会话]", note)
        for leaked in ("工程记忆", "上线前跑冒烟", "接口已经接好"):
            self.assertNotIn(leaked, note)
        self.assertEqual(self.hook("prompt-submit", {**payload, "prompt": "部署一下"}), "")
        self.assertEqual(self.hook("stop", payload), "")
        # Resumed or compacted, it is told again; it never took a session number.
        self.assertIn("[无痕会话]", self.context(self.hook("session-start", payload)))
        self.assertEqual(self.hook("prompt-submit", {**payload, "prompt": "接着上次的题"}), "")
        self.assertIn("本项目第 1 次会话", self.start("normal"))

        refused = self.memoryctl("show", "alpha", session="secret")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("无痕", refused.stderr)
        without_actor = self.run_script("memoryctl.py", ["retrieve", "上线"], env={"CLAUDE_CODE_SESSION_ID": "secret"})
        self.assertEqual(without_actor.returncode, 2)
        self.assertEqual(self.memoryctl("show", "alpha", session="normal").returncode, 0)

    def test_incognito_word_later_in_a_session_is_an_ordinary_message(self) -> None:
        self.start("s1")
        self.assertNotIn("decision", self.hook("prompt-submit", {"session_id": "s1", "cwd": str(self.project_dir), "prompt": "无痕"}))
        self.assertEqual(self.memoryctl("show", "alpha", session="s1").returncode, 0)

    def test_a_fork_of_an_incognito_session_is_incognito(self) -> None:
        origin = "8f1c0a52-3b7e-4d21-9a64-1e2f3a4b5c6d"
        self.hook("prompt-submit", {"session_id": origin, "cwd": str(self.project_dir), "prompt": "无痕"})
        fork = self.root / "fork.jsonl"
        fork.write_text(json.dumps({"type": "user", "sessionId": origin, "message": {"role": "user", "content": "题目"}}, separators=(",", ":")) + "\n", encoding="utf-8")
        payload = {"session_id": "fork", "cwd": str(self.project_dir), "transcript_path": str(fork)}
        self.assertIn("[无痕会话]", self.context(self.hook("prompt-submit", {**payload, "prompt": "接着做"})))
        self.assertEqual(self.memoryctl("show", "alpha", session="fork").returncode, 2)

    def test_a_forked_codex_thread_inherits_incognito(self) -> None:
        origin = "01a2442a-9d11-7300-910c-eff940426213"
        self.hook("prompt-submit", {"session_id": origin, "cwd": str(self.project_dir), "prompt": "无痕"}, actor="codex")
        rollout = self.root / "rollout-fork.jsonl"
        rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": "fork", "forked_from_id": origin}}) + "\n", encoding="utf-8")
        payload = {"session_id": "fork", "cwd": str(self.project_dir), "transcript_path": str(rollout)}
        self.assertIn("[无痕会话]", self.context(self.hook("prompt-submit", {**payload, "prompt": "接着做"}, actor="codex")))

    def test_incognito_word_in_a_fork_of_an_ordinary_session_is_an_ordinary_message(self) -> None:
        origin = "8f1c0a52-3b7e-4d21-9a64-1e2f3a4b5c6d"
        self.start(origin)
        fork = self.root / "fork.jsonl"
        fork.write_text(json.dumps({"type": "user", "sessionId": origin, "message": {"role": "user", "content": "题目"}},
                                   separators=(",", ":")) + "\n", encoding="utf-8")
        payload = {"session_id": "fork", "cwd": str(self.project_dir), "transcript_path": str(fork)}
        self.assertNotIn("decision", self.hook("prompt-submit", {**payload, "prompt": "无痕"}))

    def test_antigravity_rejects_the_incognito_word_in_its_own_shape(self) -> None:
        payload = {"conversationId": "c-secret", "cwd": str(self.project_dir)}
        rejected = json.loads(self.hook("prompt-submit", {**payload, "invocationNum": 0, "lastUserInput": "无痕"}, actor="antigravity"))
        self.assertEqual(rejected["terminationBehavior"], "terminate")
        self.assertIn("无痕", rejected["injectSteps"][0]["errorMessage"]["userMessage"])
        note = self.hook("prompt-submit", {**payload, "invocationNum": 0, "lastUserInput": "题目"}, actor="antigravity")
        self.assertIn("[无痕会话]", self.context(note))


class AntigravityHookTest(MemoryTestCase):
    def payload(self, conversation: str, **extra) -> dict:
        return {"conversationId": conversation, "cwd": "", "workspacePaths": [str(self.project_dir)], "transcriptPath": "", **extra}

    def test_antigravity_gets_the_brief_and_topic_todos_in_its_own_shape(self) -> None:
        self.write("项目/alpha/待办.md", TODOS)
        brief = self.open_session(self.payload("c1"), actor="antigravity")
        self.assertIn("阿尔法（alpha）· 本项目第 1 次会话", brief)
        self.assertIn('--actor antigravity show', self.open_session({**self.payload("c2"), "workspacePaths": []}, actor="antigravity"))
        # PreInvocation runs before every model call of a turn; only the first one is a new message.
        later = self.payload("c1", invocationNum=1, lastUserInput="准备上线了")
        self.assertEqual(self.hook("prompt-submit", later, actor="antigravity"), "")
        first = self.payload("c1", invocationNum=0, lastUserInput="准备上线了")
        self.assertIn("上线前跑冒烟", self.context(self.hook("prompt-submit", first, actor="antigravity")))

    def test_antigravity_subagent_is_skipped(self) -> None:
        self.write("项目/alpha/待办.md", TODOS)
        child, _ = self.antigravity_conversation([], workspace=self.project_dir, parent="c1")
        self.assertEqual(self.hook("session-start", self.payload(child), actor="antigravity"), "")

        # Before conversation_summaries.db catches up, SessionStart falls back to conversations/<id>.db.
        early_sub = "11111111-1111-4111-8111-111111111111"
        self.antigravity_conversation_db(early_sub, parent="c_root", depth=1)
        for event in ("session-start", "prompt-submit", "stop"):
            self.assertEqual(self.hook(event, self.payload(early_sub, invocationNum=0, lastUserInput="准备上线了"), actor="antigravity"), "")

        # A root conversation with conversations/<id>.db still gets session #1, and its Quote side-thread keeps hooks.
        self.antigravity_conversation_db("c_root")
        self.assertIn("本项目第 1 次会话", self.open_session(self.payload("c_root"), actor="antigravity"))
        side, _ = self.antigravity_side_thread([], parent="c_root")
        self.assertIn("上线前跑冒烟", self.context(self.hook("prompt-submit", self.payload(side, invocationNum=0, lastUserInput="准备上线了"), actor="antigravity")))


class NudgeTest(MemoryTestCase):
    def stop(self, samples: list[tuple[int, int]], **extra) -> str:
        """samples: (minutes from now, context tokens) of each request."""
        now = dt.datetime.now(dt.UTC)
        path = self.root / "transcript.jsonl"
        path.write_text(
            "\n".join(
                json.dumps({"type": "assistant", "timestamp": (now + dt.timedelta(minutes=offset)).isoformat(),
                            "message": {"id": f"m{index}", "usage": {"input_tokens": size}}})
                for index, (offset, size) in enumerate(samples)
            ),
            encoding="utf-8",
        )
        return self.hook("stop", {"session_id": "s1", "transcript_path": str(path), **extra})

    def test_stop_nudges_once_after_the_context_grew_past_the_threshold(self) -> None:
        self.assertEqual(self.stop([(-9, 5000), (-8, 5600)]), "")  # the opening context never counts
        block = json.loads(self.stop([(-9, 5000), (-8, 5600), (-7, 6200)]))
        self.assertEqual(block["decision"], "block")
        self.assertIn("现状", block["reason"])
        self.assertEqual(self.stop([(-9, 5000), (-8, 5600), (-7, 6200)]), "")  # nothing grew since the nudge
        self.assertEqual(self.stop([(-9, 5000), (1, 9000)], stop_hook_active=True), "")

    def test_dsh_stop_reads_the_session_log_by_id(self) -> None:
        """DSH hooks carry no transcript path; usage is input plus both caches."""
        session_id = "session-0f0e0d0c-0b0a-4900-8000-000000000001"
        now = dt.datetime.now(dt.UTC)
        events = [{"type": "assistant/message", "time": round((now + dt.timedelta(minutes=offset)).timestamp() * 1000),
                   "data": {"usage": {"inputTokens": 100, "cacheReadTokens": size - 150, "cacheWriteTokens": 50}}}
                  for offset, size in ((-9, 5000), (-8, 5600), (-7, 6200))]
        payload = {"session_id": session_id, "transcript_path": "", "cwd": str(self.project_dir)}
        # A live session's last frame may still be half written: the complete frames before it count.
        log = self.dsh_log(session_id, events, frames=4)
        log.write_bytes(log.read_bytes()[:-5])
        self.assertEqual(self.hook("stop", payload, actor="dsh"), "")
        last = json.loads((self.root / "state" / "logs" / "hooks.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(last["growth"], 600)
        self.dsh_log(session_id, events, frames=2)
        self.assertEqual(json.loads(self.hook("stop", payload, actor="dsh"))["decision"], "block")
        # DSH runs the hooks for its subagents too; they neither get a brief nor write memory.
        child = session_id.removeprefix("session-")[:-1] + "3"
        self.dsh_log(child, events, depth=1)
        self.assertEqual(self.hook("session-start", {**payload, "session_id": child}, actor="dsh"), "")
        self.assertEqual(self.hook("stop", {**payload, "session_id": child}, actor="dsh"), "")

        # memoryctl in DSH's shell finds the session through DSH_SESSION_ID: its save moves the checkpoint.
        other = session_id[:-1] + "2"
        self.dsh_log(other, events)
        self.open_session({**payload, "session_id": other}, actor="dsh")
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- 重试也补上了。\n")
        saved = self.memoryctl("save", "--file", "项目/alpha/现状.md", session=other, actor="dsh")
        self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
        self.assertEqual(self.hook("stop", {**payload, "session_id": other}, actor="dsh"), "")

    def test_antigravity_stop_continues_with_the_nudge_once(self) -> None:
        now = dt.datetime.now(dt.UTC)
        steps = [{"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": (now + dt.timedelta(minutes=offset)).isoformat(),
                  "input_tokens": 100, "cache_read_tokens": size - 100} for offset, size in ((-9, 5000), (-8, 5600), (-7, 6200))]
        conversation, path = self.antigravity_conversation(steps, workspace=self.project_dir)
        payload = {"conversationId": conversation, "cwd": str(self.project_dir), "transcriptPath": path.as_posix()}
        self.assertEqual(self.hook("stop", {**payload, "continuationActive": True}, actor="antigravity"), "")
        nudge = json.loads(self.hook("stop", {**payload, "continuationActive": False}, actor="antigravity"))
        self.assertEqual(nudge["decision"], "continue")
        self.assertIn("现状", nudge["reason"])

        # memoryctl in Antigravity's shell finds the conversation through ANTIGRAVITY_CONVERSATION_ID.
        self.open_session(payload, actor="antigravity")
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- 重试也补上了。\n")
        saved = self.memoryctl("save", "--file", "项目/alpha/现状.md", session=conversation, actor="antigravity")
        self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
        self.assertIn(f"memory: antigravity {conversation[-8:]} save", self.git_log()[0])

    def test_antigravity_stop_resets_growth_at_checkpoint(self) -> None:
        now = dt.datetime.now(dt.UTC)
        def step(offset: int, tokens: int | None = None, *, kind: str = "PLANNER_RESPONSE", source: str = "MODEL"):
            item = {"source": source, "type": kind, "created_at": (now + dt.timedelta(minutes=offset)).isoformat()}
            if tokens is not None:
                item["input_tokens"] = 100
                item["cache_read_tokens"] = tokens - 100
            return item

        conversation, path = self.antigravity_conversation([
            step(-10, 5000),
            step(-9, 5400),
            step(-8, 5800, kind="CHECKPOINT", source="SYSTEM"),
            step(-7, 2000),
            step(-6, 2300),
        ], workspace=self.project_dir)
        payload = {"conversationId": conversation, "cwd": str(self.project_dir), "transcriptPath": path.as_posix()}
        self.assertEqual(self.hook("stop", payload, actor="antigravity"), "")
        last = json.loads((self.root / "state" / "logs" / "hooks.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(last["growth"], 700)

        self.antigravity_transcript(conversation, [step(-5, 2800)], start_index=5, append=True)
        nudge = json.loads(self.hook("stop", payload, actor="antigravity"))
        self.assertEqual(nudge["decision"], "continue")

    def test_a_save_resets_the_growth(self) -> None:
        self.start("s1")
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- 重试也补上了。\n")
        saved = self.memoryctl("save", "--file", "项目/alpha/现状.md", session="s1")
        self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
        self.assertEqual(self.stop([(-9, 5000), (-8, 9000)]), "")
        self.assertEqual(self.stop([(-9, 5000), (-8, 9000), (1, 9500)]), "")
        self.assertIn("block", self.stop([(-9, 5000), (-8, 9000), (1, 9500), (2, 10500)]))


if __name__ == "__main__":
    unittest.main()

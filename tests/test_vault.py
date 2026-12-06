"""Writing 现状 and 待办 through memoryctl save, cross-session conflicts, retrieval and removing a project."""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import sqlite3
import tomllib
import unittest
from unittest.mock import patch

from _env import MemoryTestCase
import memory_config
import memoryctl
import memory_state


class SaveTest(MemoryTestCase):
    def test_save_checks_size_and_todo_conditions(self) -> None:
        self.start("s1")
        state = self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n" + "- 很长的一行。\n" * 400)
        todo = self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- [某天 2026-01-01] 写错的条件\n  续行\n")
        result = self.memoryctl("save", "--file", str(state), "--file", str(todo), session="s1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("超过 1536 字节", result.stdout)
        self.assertIn("第 3 行", result.stdout)
        self.assertIn("第 4 行", result.stdout)
        self.assertEqual(self.git_log(), ["init"])

    def test_state_takes_only_the_two_sections(self) -> None:
        self.start("s1")
        state = self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n## 目标\n\n- 做完。\n\n## 环境事实\n\n- 网卡坏了。\n")
        result = self.memoryctl("save", "--file", str(state), session="s1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("第 3 行", result.stdout)
        self.assertNotIn("第 7 行", result.stdout)
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n## 环境事实\n\n- 网卡坏了。\n\n## 正在做\n\n#123 号工单等配件。\n\n```\n# 到货后重启\n```\n")
        self.assertEqual(self.memoryctl("save", "--file", str(state), session="s1").returncode, 0)

    def test_duplicate_todo_lines_are_rejected_before_commit(self) -> None:
        self.start("s1")
        todo = self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- [起始日 2026-10-28] 测试\n- [起始日 2026-10-28] 测试\n")
        result = self.memoryctl("save", "--file", str(todo), session="s1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("第 4 行：和第 3 行完全相同", result.stdout)
        self.assertEqual(self.git_log(), ["init"])

    def test_conditional_todos_wait_and_the_session_condition_is_gone(self) -> None:
        self.start("s1")
        self.start("s2")
        todo = self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- [会话 +3] 复查重试效果\n")
        self.assertIn("条件只能是 起始日、话题", self.memoryctl("save", "--file", str(todo), session="s2").stdout)
        todo = self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- [起始日 2999-12-01] 续费\n- [话题 部署、上线] 上线前跑冒烟\n")
        result = self.memoryctl("save", "--file", str(todo), session="s2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("另有 2 条未到时机", result.stdout)
        self.assertTrue(self.git_log()[0].startswith("memory: claude s2 save"))

    def test_save_notes_each_todo_once_and_keeps_an_existing_note(self) -> None:
        self.start("s1")
        today = dt.date.today().isoformat()
        todo = self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- 新的\n- 旧的（记于 2026-01-02）\n")
        self.assertEqual(self.memoryctl("save", "--file", str(todo), session="s1").returncode, 0)
        self.assertEqual(self.read("项目/alpha/待办.md"), f"# 阿尔法：待办\n\n- 新的（记于 {today}）\n- 旧的（记于 2026-01-02）\n")
        [item, _] = json.loads(self.memoryctl("overview").stdout)["projects"][0]["todos"]
        self.assertEqual(item["text"], "新的")

    def test_save_stamps_state_items_and_excludes_stamps_from_size_and_index(self) -> None:
        day = dt.date.today()
        today = day.isoformat()
        old = (day - dt.timedelta(days=10)).isoformat()
        rel = "项目/alpha/现状.md"
        heading = "# 阿尔法：现状\n\n## 环境事实\n\n"
        self.write(rel, heading + (
            f"- 保留不动（核于 {old}）\n"
            f"- 漏抄日期（核于 {old}）\n"
            f"- 显式续期（核于 {old}）\n"
            f"- 改了正文（核于 {old}）\n"
        ))
        self.commit_all()
        self.start("s1")

        # Invalid calendar date, malformed format, and future date are refused before commit.
        for bad_line, expected in (
            ("- 坏日期（核于 2026-02-30）\n", "核于日期要写成合法的 YYYY-MM-DD"),
            ("- 缺零（核于 2026-1-20）\n", "核于日期要写成合法的 YYYY-MM-DD"),
            ("- 未来（核于 2999-01-01）\n", "核于日期不能晚于今天"),
        ):
            self.write(rel, heading + bad_line)
            bad = self.memoryctl("save", "--file", rel, session="s1")
            self.assertEqual(bad.returncode, 1, bad_line)
            self.assertIn(expected, bad.stdout)

        # Unchanged keeps old date (even if dropped), edited text refreshes, explicit today renews, code fences untouched.
        self.write(rel, heading + (
            f"- 保留不动（核于 {old}）\n"
            "- 漏抄日期\n"
            f"- 显式续期（核于 {today}）\n"
            f"- 改了正文之后（核于 {old}）\n"
            "- 新增条目\n\n"
            "```\n- 代码块内不打日期\n```\n\n"
            "~~~\n- 波浪围栏内不打日期\n~~~\n"
        ))
        saved = self.memoryctl("save", "--file", rel, session="s1")
        self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
        self.assertEqual(self.read(rel), heading + (
            f"- 保留不动（核于 {old}）\n"
            f"- 漏抄日期（核于 {old}）\n"
            f"- 显式续期（核于 {today}）\n"
            f"- 改了正文之后（核于 {today}）\n"
            f"- 新增条目（核于 {today}）\n\n"
            "```\n- 代码块内不打日期\n```\n\n"
            "~~~\n- 波浪围栏内不打日期\n~~~\n"
        ))

        # Size limit ignores trailing stamps: raw bytes exceed 1536, content bytes stay under.
        body_lines = [f"- 条目{i:02d}：{'甲' * 40}" for i in range(11)]
        near_limit = heading + "\n".join(body_lines) + "\n"
        expected_bytes = len(near_limit.encode("utf-8"))
        self.assertLessEqual(expected_bytes, 1536)
        path = self.write(rel, near_limit)
        self.assertEqual(self.memoryctl("save", "--file", rel, session="s1").returncode, 0)
        self.assertGreater(path.stat().st_size, 1536)
        self.assertIn(f"已用 {expected_bytes}/1536 字节", self.memoryctl("show", "alpha", session="s1").stdout)
        alpha = json.loads(self.memoryctl("overview").stdout)["projects"][0]
        self.assertEqual(alpha["state_bytes"], expected_bytes)

        # A 1536-byte draft without a trailing newline becomes 1537 bytes once normalized, so save refuses it upfront.
        exact_no_nl = heading + "- " + "a" * (1536 - len((heading + "- ").encode("utf-8")))
        self.assertEqual(len(exact_no_nl.encode("utf-8")), 1536)
        self.write(rel, exact_no_nl)
        over_after_nl = self.memoryctl("save", "--file", rel, session="s1")
        self.assertEqual(over_after_nl.returncode, 1)
        self.assertIn("超过 1536 字节（现为 1537）", over_after_nl.stdout)
        self.write(rel, near_limit)
        self.assertEqual(self.memoryctl("save", "--file", rel, session="s1").returncode, 0)

        # Search units strip trailing stamps so pure date renewals keep the same content hash.
        found = json.loads(self.memoryctl("retrieve", "条目00", "--json").stdout)
        self.assertNotIn("核于", found["results"][0]["excerpt"])
        db = self.root / "state" / "state.sqlite"
        unit_sha = "SELECT sha FROM units WHERE rel_path=?"
        renewed = self.read(rel).replace(f"（核于 {today}）", f"（核于 {old}）", 1)
        with contextlib.closing(sqlite3.connect(db)) as conn:
            sha_before = conn.execute(unit_sha, (rel,)).fetchone()[0]
            self.write(rel, renewed)
            saved = self.memoryctl("save", "--file", rel, session="s1")
            self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
            self.assertIn("已提交 ", saved.stdout)
            sha_after = conn.execute(unit_sha, (rel,)).fetchone()[0]
        self.assertEqual(sha_before, sha_after)

        # A non-UTF-8 state file falls back to raw byte size instead of failing overview for every project.
        raw_gbk = "非 UTF-8 现状".encode("gbk")
        (self.vault / "无归属/现状.md").write_bytes(raw_gbk)
        unassigned = json.loads(self.memoryctl("overview").stdout)["projects"][-1]
        self.assertEqual(unassigned["state_bytes"], len(raw_gbk))

    def test_saving_a_state_that_tells_what_happened_only_reminds(self) -> None:
        self.start("s1")
        state = self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- 10-31 发现沙箱不行，已改回。\n- 订单 11-24 到期。\n")
        saved = self.memoryctl("save", "--file", str(state), session="s1")
        self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
        self.assertIn("第 3 行像事情的经过", saved.stdout)
        self.assertNotIn("第 4 行", saved.stdout)

    def test_a_file_changed_by_another_session_after_reading_is_rejected_once(self) -> None:
        self.start("a")
        self.start("b")
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- B 加了重试。\n")
        self.assertEqual(self.memoryctl("save", "--file", "项目/alpha/现状.md", session="b").returncode, 0)
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- A 的旧认识。\n")
        rejected = self.memoryctl("save", "--file", "项目/alpha/现状.md", session="a")
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("被别的会话改过", rejected.stdout)
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- B 加了重试，A 补了超时。\n")
        self.assertEqual(self.memoryctl("save", "--file", "项目/alpha/现状.md", session="a").returncode, 0)

    def test_another_project_must_be_read_before_it_is_written(self) -> None:
        self.start("s1")
        self.write("无归属/现状.md", "# 无归属：现状\n\n- 改了。\n")
        rejected = self.memoryctl("save", "--file", "无归属/现状.md", session="s1")
        self.assertIn("先运行 show", rejected.stdout)
        self.memoryctl("show", "unassigned", session="s1")
        self.assertEqual(self.memoryctl("save", "--file", "无归属/现状.md", session="s1").returncode, 0)

    def test_only_state_todo_and_table_are_writable(self) -> None:
        self.start("s1")
        log = self.write("项目/alpha/笔记.md", "# 手写\n\n正文\n")
        self.assertIn("只能 save", self.memoryctl("save", "--file", str(log), session="s1").stdout)

    def test_save_keeps_passwords_and_refuses_paths_outside_the_vault(self) -> None:
        self.start("s1")
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n## 环境事实\n\n- 数据库密码：abc12345\n")
        self.assertEqual(self.memoryctl("save", "--file", "项目/alpha/现状.md", session="s1").returncode, 0)
        commits = self.git_log()
        outside = self.memoryctl("show", "..\\..\\x.md", session="s1")
        self.assertEqual((outside.returncode, outside.stdout), (2, ""))
        self.assertIn("不在记忆库", outside.stderr)
        self.assertEqual(self.git_log(), commits)

    def test_a_host_save_without_its_session_is_refused(self) -> None:
        self.write("项目/alpha/现状.md", "# 阿尔法：现状\n\n- 改了。\n")
        refused = self.run_script("memoryctl.py", ["--actor", "codex", "save", "--file", "项目/alpha/现状.md"])
        self.assertEqual(refused.returncode, 2)
        self.assertIn("CODEX_THREAD_ID", refused.stderr)

    def test_saving_the_project_table_checks_its_rows(self) -> None:
        self.write("项目/README.md", self.read("项目/README.md") + "| 贝塔 | Beta | 没有路径 |  |\n")
        rejected = self.memoryctl("save", "--file", "项目/README.md")
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("第 6 行：project_id", rejected.stdout)
        self.commit_all()
        check = self.memoryctl("check")
        self.assertEqual(check.returncode, 1)
        self.assertIn("第 6 行：project_id", check.stdout)

    def test_a_failed_second_desktop_write_restores_the_first(self) -> None:
        rels = ["项目/alpha/现状.md", "项目/alpha/待办.md"]
        before = {rel: (self.vault / rel).read_bytes() for rel in rels}
        edits = [{"path": rel, "revision": memoryctl.revision(before[rel]), "text": f"# 新版本\n\n- {rel}"}
                 for rel in rels]
        replace = memory_state.replace_file

        def fail_second(path, content):
            if path.name == "待办.md":
                raise OSError("第二份文件写入失败")
            replace(path, content)

        settings = tomllib.loads(self.config.read_text(encoding="utf-8"))
        errors = io.StringIO()
        with (patch.object(memory_config, "load", return_value=settings), patch.object(memory_config, "exists", return_value=True),
              patch.object(memory_state, "replace_file", side_effect=fail_second),
              patch("sys.stdin", io.StringIO(json.dumps(edits, ensure_ascii=False))), contextlib.redirect_stderr(errors)):
            self.assertEqual(memoryctl.main(["save", "--stdin-json"]), 2)
        self.assertIn("第二份文件写入失败", errors.getvalue())
        self.assertEqual({rel: (self.vault / rel).read_bytes() for rel in rels}, before)
        self.assertEqual(self.memoryctl("check").stdout.strip(), "ok")
        import memory_vault
        self.assertTrue(memory_vault.contains("d:\\", "d:\\work\\demo"))
        self.assertFalse(memory_vault.contains("d:\\", "c:\\work\\demo"))
        self.assertEqual(self.git_log(), ["init"])


class RetrieveAndRemoveTest(MemoryTestCase):
    def test_retrieve_finds_todos_by_keywords(self) -> None:
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- 修好登录超时\n")
        result = self.memoryctl("retrieve", "登录超时")
        self.assertEqual(result.stdout.count("修好登录超时"), 1)
        self.assertIn("只按关键词", result.stdout)
        found = json.loads(self.memoryctl("retrieve", "登录超时", "--json").stdout)
        self.assertEqual((found["semantic"], found["results"][0]["path"]), (False, "项目/alpha/待办.md"))

    def test_show_says_how_much_of_its_limit_a_state_uses(self) -> None:
        size = len(self.read("项目/alpha/现状.md").encode("utf-8"))
        self.assertIn(f"===== 项目/alpha/现状.md（已用 {size}/1536 字节） =====", self.memoryctl("show", "alpha", session="s1").stdout)

    def archive(self, session: str, cwd: str, *entries: tuple[str, str, str]) -> None:
        host, _, session_id = session.partition(":")
        path = self.root / "state" / "archive" / host / f"{session_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [{"session": session, "cwd": cwd, "started": entries[0][2]}, *({"kind": kind, "text": text, "at": at} for kind, text, at in entries)]
        path.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")

    def test_overview_marks_due_todos_and_lists_archived_sessions_by_last_activity(self) -> None:
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- 补重试\n- [起始日 2999-01-01] 续费\n")
        self.archive("claude:older", str(self.project_dir), ("用户", "[Request interrupted by user]", "2026-10-01T01:00:00+00:00"), ("用户", "修好\n登录超时", "2026-10-01T01:01:00+00:00"))
        self.archive("codex:newer", str(self.project_dir / "sub"), ("用户", "加重试", "2026-09-01T01:00:00+00:00"), ("助手", "好", "2026-10-03T01:00:00+00:00"))
        self.archive("claude:elsewhere", str(self.root / "elsewhere"), ("用户", "无关", "2026-10-02T01:00:00+00:00"))
        result = self.memoryctl("overview")
        self.assertEqual(result.returncode, 0, result.stderr)
        alpha, unassigned = json.loads(result.stdout)["projects"]
        self.assertEqual(unassigned["id"], "unassigned")
        self.assertEqual([(todo["text"], todo["due"]) for todo in alpha["todos"]], [("补重试", True), ("续费", False)])
        self.assertEqual([(item["title"], item["host"], item["turns"]) for item in alpha["archived"]], [("加重试", "codex", 1), ("修好 登录超时", "claude", 1)])
        self.assertEqual([item["title"] for item in unassigned["archived"]], ["无关"])
        self.assertEqual(alpha["directories"], [str(self.project_dir)])
        self.assertEqual(alpha["summary"], "测试项目")

    def test_show_session_returns_the_transcript_and_needs_one_match(self) -> None:
        self.archive("claude:abc", str(self.project_dir), ("用户", "[Request interrupted by user]", "2026-10-01T01:00:00+00:00"), ("用户", "问题", "2026-10-01T01:01:00+00:00"), ("命令", "git status", "2026-10-01T01:02:00+00:00"))
        result = self.memoryctl("show-session", "claude:abc")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([(entry["kind"], entry["text"]) for entry in json.loads(result.stdout)["entries"]], [("用户", "问题"), ("命令", "git status")])
        self.assertEqual(json.loads(self.memoryctl("show-session", "abc").stdout)["session"], "claude:abc")
        self.assertNotEqual(self.memoryctl("show-session", "nothing").returncode, 0)
        self.assertNotEqual(self.memoryctl("show-session", "").returncode, 0)

    def test_add_and_update_project_rows(self) -> None:
        bad = self.memoryctl("add-project", "Beta", "--name", "贝塔", "--dir", "没有路径")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("project_id", bad.stdout)
        self.assertIn("绝对路径", bad.stdout)
        added = self.memoryctl("add-project", "beta", "--name", "贝塔", "--dir", r"D:\My Projects\贝塔", "--summary", "第二个项目")
        self.assertEqual(added.returncode, 0, added.stdout + added.stderr)
        self.assertEqual(self.read("项目/beta/待办.md"), "# 贝塔：待办\n")
        self.assertEqual(self.memoryctl("add-project", "beta", "--name", "贝塔", "--dir", r"D:\贝塔").returncode, 1)
        updated = self.memoryctl("update-project", "beta", "--name", "贝塔二", "--dir", r"D:\My Projects\贝塔", "--dir", r"D:\贝塔二", "--summary", "改了")
        self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
        self.assertIn(r"| 贝塔二 | beta | D:\My Projects\贝塔；D:\贝塔二 | 改了 |", self.read("项目/README.md"))
        self.assertEqual(self.memoryctl("check").stdout.strip(), "ok")
        import memory_vault
        self.assertTrue(memory_vault.contains("d:\\", "d:\\work\\demo"))
        self.assertFalse(memory_vault.contains("d:\\", "c:\\work\\demo"))

    def test_exclude_and_include_directories(self) -> None:
        for refused in ("相对路径", str(self.project_dir), str(self.root)):
            self.assertEqual(self.memoryctl("exclude", refused).returncode, 1, refused)
        spaced = self.root / "work" / "temp space"
        added = self.memoryctl("exclude", str(spaced) + "\\")
        self.assertEqual(added.returncode, 0, added.stdout + added.stderr)
        self.assertIn(f"- {spaced}\n", self.read("排除目录.md"))
        self.assertTrue(self.git_log()[0].startswith("memory: human exclude "))
        self.assertEqual(self.memoryctl("exclude", str(spaced)).returncode, 1)
        nested = self.memoryctl("exclude", str(spaced / "sub"))
        self.assertEqual(nested.returncode, 1)
        self.assertIn("已被排除目录", nested.stdout)
        # Adding a project under an excluded directory is rejected until it is included again.
        blocked = self.memoryctl("add-project", "blocked", "--name", "冲突", "--dir", str(spaced / "sub"))
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("已被排除", blocked.stdout)
        self.assertEqual(json.loads(self.memoryctl("system").stdout)["excluded"], [str(spaced)])
        self.assertEqual(self.memoryctl("include", str(spaced).upper()).returncode, 0)
        self.assertNotIn(str(spaced), self.read("排除目录.md"))
        self.assertEqual(self.memoryctl("include", str(spaced)).returncode, 1)
        self.assertEqual(self.memoryctl("check").stdout.strip(), "ok")
        import memory_vault
        self.assertTrue(memory_vault.contains("d:\\", "d:\\work\\demo"))
        self.assertFalse(memory_vault.contains("d:\\", "c:\\work\\demo"))

    def test_check_reports_malformed_excluded_file(self) -> None:
        self.write("排除目录.md", "# 排除目录\n\n- 不是路径\n- D:\\a\n- d:\\a\n")
        checked = self.memoryctl("check")
        self.assertEqual(checked.returncode, 1)
        self.assertIn("排除目录.md：第 3 行", checked.stdout)
        self.assertIn("排除目录.md：第 5 行", checked.stdout)

    def test_a_forked_session_repeating_its_parent_is_found_once(self) -> None:
        for session in ("claude:aaaa1111", "claude:bbbb2222"):
            self.archive(session, str(self.project_dir), ("用户", "修好登录超时", "2026-10-01T08:00:00Z"))
        found = json.loads(self.memoryctl("retrieve", "登录超时", "--json").stdout)
        self.assertEqual(len(found["chunks"]), 1)

    def test_a_moved_project_directory_keeps_the_old_one_while_sessions_are_archived_there(self) -> None:
        self.archive("claude:aaaa1111", str(self.project_dir), ("用户", "修好登录超时", "2026-10-01T08:00:00Z"))
        moved = self.root / "work" / "alpha-new"
        # A bad path in a moved row must be rejected rather than silently stripped while restoring the old directory.
        self.start("s1")
        self.memoryctl("show", "项目/README.md", session="s1")
        bad_table = self.write("项目/README.md", self.read("项目/README.md").replace(f"| {self.project_dir} |", f"| {moved}；相对路径 |"))
        bad_save = self.memoryctl("save", "--file", str(bad_table), session="s1")
        self.assertEqual(bad_save.returncode, 1)
        self.assertIn("不是合法的本机绝对路径", bad_save.stdout)
        # As a host does it: edit the working table, then save it.
        table = self.write("项目/README.md", self.read("项目/README.md").replace(f"| {moved}；相对路径 |", f"| {moved} |"))
        result = self.memoryctl("save", "--file", str(table), session="s1")
        self.assertIn(f"保留旧目录 阿尔法：{self.project_dir}", result.stdout)
        self.assertIn(f"| {moved}；{self.project_dir} | 测试项目 |", self.read("项目/README.md"))
        found = json.loads(self.memoryctl("retrieve", "登录超时", "--json", "--project-id", "alpha").stdout)
        self.assertEqual([chunk["session"] for chunk in found["chunks"]], ["claude:aaaa1111"])
        # Dropping a directory without adding one is done as asked.
        self.assertNotIn("保留", self.memoryctl("update-project", "alpha", "--name", "阿尔法", "--dir", str(moved), "--summary", "测试项目").stdout)
        self.assertIn(f"| {moved} | 测试项目 |", self.read("项目/README.md"))

    def test_a_session_put_under_another_project_stays_there_until_put_back(self) -> None:
        self.archive("claude:aaaa1111", str(self.project_dir), ("用户", "修好登录超时", "2026-10-01T08:00:00Z"))
        path = self.root / "state" / "archive" / "claude" / "aaaa1111.jsonl"
        sessions = lambda project: [chunk["session"] for chunk in json.loads(
            self.memoryctl("retrieve", "登录超时", "--json", "--project-id", project).stdout)["chunks"]]
        self.assertIn("归到 无归属", self.memoryctl("move-session", "unassigned", "--session", "aaaa1111").stdout)
        self.assertEqual(sessions("unassigned"), ["claude:aaaa1111"])
        self.assertIn('"project": "unassigned"', path.read_text(encoding="utf-8"))  # kept with the archive itself
        self.assertNotEqual(self.memoryctl("move-session", "nowhere", "--session", "aaaa1111").returncode, 0)
        for project in ("gamma", "delta"):  # ids of one length leave the archive's size as it was
            self.memoryctl("add-project", project, "--name", project, "--dir", str(self.root / project))
            self.memoryctl("move-session", project, "--session", "aaaa1111")
            self.assertEqual(sessions(project), ["claude:aaaa1111"])
        self.memoryctl("move-session", "alpha", "--session", "aaaa1111")  # its directory's project: back to following the directory
        self.assertEqual(sessions("alpha"), ["claude:aaaa1111"])
        self.assertNotIn('"project"', path.read_text(encoding="utf-8"))

    def test_remove_project_drops_its_files_in_one_commit_and_its_archive_goes_to_unassigned(self) -> None:
        self.archive("claude:aaaa1111", str(self.project_dir), ("用户", "修好登录超时", "2026-10-01T08:00:00Z"))
        draft = self.read("项目/alpha/现状.md")
        self.write("项目/alpha/现状.md", draft + "\n- 还没保存的草稿。\n")
        self.assertIn("先 save 或还原", self.memoryctl("remove-project", "alpha").stdout)
        self.write("项目/alpha/现状.md", draft)
        self.write("项目/alpha/草稿.txt", "不属于记忆库结构的杂文件")  # goes to the recycle bin, not in the way
        result = self.memoryctl("remove-project", "alpha")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git_log(), ["memory: human remove project alpha", "init"])
        self.assertFalse((self.vault / "项目/alpha").exists())
        found = json.loads(self.memoryctl("retrieve", "登录超时", "--json", "--project-id", "unassigned").stdout)
        self.assertEqual([chunk["session"] for chunk in found["chunks"]], ["claude:aaaa1111"])
        self.assertNotIn("alpha", self.read("项目/README.md"))
        self.assertEqual(self.memoryctl("check").stdout.strip(), "ok")
        import memory_vault
        self.assertTrue(memory_vault.contains("d:\\", "d:\\work\\demo"))
        self.assertFalse(memory_vault.contains("d:\\", "c:\\work\\demo"))


if __name__ == "__main__":
    unittest.main()

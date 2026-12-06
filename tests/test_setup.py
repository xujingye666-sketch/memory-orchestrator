"""Setup from the repository into a throwaway home and host homes, and the retrieval settings it leaves to the desktop."""
import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from _env import MemoryTestCase, SCRIPTS

sys.path.insert(0, str(SCRIPTS))


class SetupTest(MemoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "home"
        self.new_vault = self.root / "新的记忆库"
        for directory in (self.claude_home, self.codex_home, self.antigravity_home):
            directory.mkdir(parents=True)
        # Everything setup would default to lies in the temporary root, whatever a test forgets to pass.
        self.setup_env = {**self.env, "USERPROFILE": str(self.root / "user"), "LOCALAPPDATA": str(self.root / "local")}
        self.setup_env.pop("AGENT_MEMORY_CONFIG")
        (self.home / "config").mkdir(parents=True)
        (self.home / "config" / "agent-memory.toml").write_text(
            f'memory_root = "{self.new_vault.as_posix()}"\nclaude_home = "{self.claude_home.as_posix()}"\n'
            f'codex_home = "{self.codex_home.as_posix()}"\nantigravity_home = "{self.antigravity_home.as_posix()}"\n'
            f'dsh_home = "{self.dsh_home.as_posix()}"\ndsh_app = "{(self.root / "dsh-app").as_posix()}"\n', encoding="utf-8")

    def setup_run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "memoryctl.py"), "setup", "--home", str(self.home),
                               "--no-task", "--json", *args], capture_output=True, text=True, encoding="utf-8", env=self.setup_env)

    def installed(self, *args: str) -> dict:
        result = self.setup_run(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def home_memoryctl(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-X", "utf8", str(self.home / "scripts" / "memoryctl.py"), *args],
                              capture_output=True, text=True, encoding="utf-8", env=self.setup_env)

    def test_the_default_home_avoids_a_profile_path_commands_cannot_take_unquoted(self):
        import memory_setup
        from unittest import mock

        spaced, shared = self.root / "Jane Doe" / "Local", self.root / "shared"
        spaced.mkdir(parents=True)
        shared.mkdir()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(spaced), "ProgramData": str(shared)}),                 mock.patch.object(memory_setup, "_short_path", side_effect=lambda path: str(path).replace("\\", "/")):
            self.assertEqual(memory_setup.default_home(), shared / "memory-orchestrator")
            with self.assertRaises(memory_setup.SetupError):
                memory_setup.shell_path(spaced / "memory-orchestrator")

    def test_a_fresh_machine_gets_a_vault_hooks_and_skills_and_a_second_run_changes_nothing(self):
        settings = self.claude_home / "settings.json"
        foreign = {"type": "command", "command": "lint.cmd"}
        settings.write_text(json.dumps({"theme": "dark", "hooks": {"Stop": [{"hooks": [foreign]}]}}), encoding="utf-8")
        named = self.root / "config" / "hooks.json"  # Antigravity's config sits beside its data directory
        named.parent.mkdir()
        named.write_text(json.dumps({"lint": {"Stop": [foreign]}}), encoding="utf-8")

        report = self.installed()
        self.assertEqual(report["hosts"], ["claude", "codex", "antigravity"])
        self.assertIn("vault:created", report["changed"])
        self.assertTrue((self.new_vault / "项目" / "README.md").is_file())
        log = subprocess.run(["git", "-C", str(self.new_vault), "log", "--format=%s"], capture_output=True, text=True, encoding="utf-8").stdout
        self.assertEqual(log.split("\n")[0], "memory: 建立记忆库")
        self.assertEqual(self.home_memoryctl("check").stdout.strip(), "ok")

        claude = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(claude["theme"], "dark")
        stop_hooks = [hook for group in claude["hooks"]["Stop"] for hook in group["hooks"]]
        self.assertIn(foreign, stop_hooks)
        self.assertTrue(any("memory_hooks.py" in " ".join(hook.get("args", [])) for hook in stop_hooks))
        self.assertIn("lint", json.loads(named.read_text(encoding="utf-8")))
        self.assertIn("agent-memory", json.loads(named.read_text(encoding="utf-8")))
        skill = (self.codex_home / "skills" / "agent-memory-vault" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(f"{(self.home.resolve() / 'memoryctl.cmd').as_posix()} --actor codex", skill)
        self.assertNotIn("{{", skill)

        self.assertEqual(self.installed()["changed"], [])
        self.assertEqual(self.setup_run("--verify").returncode, 0)
        (self.home / "scripts" / "stale.py").write_text("", encoding="utf-8")
        drift = self.setup_run("--verify")
        self.assertEqual(drift.returncode, 1)
        self.assertIn("stale:scripts/stale.py", json.loads(drift.stdout)["changed"])

    def test_previewing_a_home_that_holds_only_its_config_touches_nothing(self):
        # An install from before the payload layout: no Runtime files and no host templates in the home yet.
        preview = self.setup_run("--verify")
        self.assertEqual(preview.returncode, 1, preview.stderr)
        report = json.loads(preview.stdout)
        self.assertIn("hooks:claude", report["changed"])
        self.assertIn("skill:codex", report["changed"])
        self.assertFalse((self.home / "scripts").exists())
        self.assertFalse((self.claude_home / "settings.json").exists())

    def test_unticking_a_host_removes_only_this_systems_hooks_and_skill(self):
        self.installed()
        hooks = self.codex_home / "hooks.json"
        current = json.loads(hooks.read_text(encoding="utf-8"))
        current["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "notify.cmd"}]})
        hooks.write_text(json.dumps(current), encoding="utf-8")
        report = self.installed("--hosts", "claude")
        self.assertEqual(report["hosts"], ["claude"])
        self.assertEqual(json.loads(hooks.read_text(encoding="utf-8")), {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify.cmd"}]}]}})
        self.assertFalse((self.codex_home / "skills" / "agent-memory-vault").exists())

    def test_a_folder_with_other_files_is_refused_and_an_old_vault_gets_new_rules(self):
        self.new_vault.mkdir()
        (self.new_vault / "notes.txt").write_text("x", encoding="utf-8")
        refused = self.setup_run()
        self.assertEqual(refused.returncode, 2)
        self.assertIn("不是记忆库", refused.stderr)
        fresh = self.root / "fresh-home"
        first = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "memoryctl.py"), "setup", "--home", str(fresh), "--vault",
                                str(self.new_vault), "--no-task", "--json"], capture_output=True, text=True, encoding="utf-8", env=self.setup_env)
        self.assertEqual(first.returncode, 2)
        self.assertFalse((fresh / "config" / "agent-memory.toml").exists())  # the wizard still offers to install
        self.write("AGENTS.md", "# 旧规则\n")
        self.commit_all()
        report = self.installed("--vault", str(self.vault))
        self.assertIn("vault:updated", report["changed"])
        self.assertEqual(self.read("AGENTS.md"), (SCRIPTS.parent / "templates" / "vault" / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertEqual(self.git_log()[0], "memory: 更新记忆规则")

    def test_setup_migrates_legacy_three_column_project_table_to_four_columns(self):
        legacy = (
            "# 项目归属\n\n说明保留。\n\n"
            "| 项目名称 | project_id | 本机目录与职责 |\n"
            "| --- | --- | --- |\n"
            f"| 阿尔法 | alpha | {self.project_dir}；D:\\旧目录；测试项目；含分号职责 |\n"
            "| 空段说明 | split | D:\\主目录；；D:\\Shared |\n"
            "| 无职责 | bare | D:\\裸目录 |\n"
        )
        self.write("项目/README.md", legacy)
        self.commit_all()
        self.installed("--vault", str(self.vault))
        self.write("项目/README.md", legacy)
        # Uncommitted edits to the legacy table must stop migration instead of being committed implicitly.
        refused = self.setup_run()
        self.assertEqual(refused.returncode, 2)
        self.assertIn("未提交的改动", refused.stderr)
        self.commit_all()
        verified = self.setup_run("--verify")
        self.assertEqual(verified.returncode, 1, verified.stderr)
        self.assertIn("vault:table", json.loads(verified.stdout)["changed"])
        migrated = self.installed()
        self.assertIn("vault:updated", migrated["changed"])
        table = self.read("项目/README.md")
        self.assertIn("| 项目名称 | project_id | 本机目录 | 职责 |", table)
        self.assertIn(f"| 阿尔法 | alpha | {self.project_dir}；D:\\旧目录 | 测试项目；含分号职责 |", table)
        self.assertIn("| 空段说明 | split | D:\\主目录 | ；D:\\Shared |", table)
        self.assertIn("| 无职责 | bare | D:\\裸目录 |  |", table)
        self.assertIn("说明保留。", table)
        self.assertEqual(self.home_memoryctl("check").stdout.strip(), "ok")
        self.assertEqual(self.installed("--verify")["changed"], [])

    def test_retrieval_choices_bring_their_thresholds_and_keep_the_key(self):
        self.installed()

        def choose(changes: dict) -> dict:
            result = subprocess.run([sys.executable, "-X", "utf8", str(self.home / "scripts" / "memoryctl.py"), "retrieval", "set"],
                                    input=json.dumps(changes), capture_output=True, text=True, encoding="utf-8", env=self.setup_env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        zhipu = choose({"embedding": {"provider": "api", "url": "https://open.bigmodel.cn/api/paas/v4/embeddings", "api_key": "zhipu-secret",
                                      "model": "embedding-3", "dimensions": 1024}})
        self.assertEqual(zhipu["pointers"], {"threshold": 3.1, "topic_similarity": 0.7})
        self.assertFalse(zhipu["needs_calibration"])
        self.assertTrue(zhipu["embedding"]["has_key"])
        self.assertNotIn("zhipu-secret", json.dumps(zhipu))
        renamed = choose({"embedding": {"provider": "api", "url": "https://open.bigmodel.cn/api/paas/v4/embeddings", "model": "other"}})
        self.assertTrue(renamed["needs_calibration"])
        self.assertTrue(renamed["embedding"]["has_key"])

        def refused(changes: dict) -> str:
            result = subprocess.run([sys.executable, "-X", "utf8", str(self.home / "scripts" / "memoryctl.py"), "retrieval", "set"],
                                    input=json.dumps(changes), capture_output=True, text=True, encoding="utf-8", env=self.setup_env)
            self.assertEqual(result.returncode, 2)
            return result.stderr

        self.assertIn("API Key", refused({"embedding": {"provider": "api", "url": "https://example.com/v1/embeddings", "model": "other"}}))
        refused({"rerank": {"provider": "local", "model": "qwen3-embedding-0.6b"}})


class LocalModelTest(MemoryTestCase):
    """The local provider talks to the server at [local] port; the fake model stands in for llama.cpp."""

    def test_local_embeddings_prefix_queries_and_local_rerank_orders(self):
        port = self.model.server_address[1]
        self.config.write_text(self.config.read_text(encoding="utf-8").replace("[nudge]", f"[local]\nport = {port}\napi_key = \"local-key\"\n\n[nudge]"),
                               encoding="utf-8")
        with self.config.open("a", encoding="utf-8") as handle:
            handle.write('[embedding]\nprovider = "local"\nmodel = "qwen3-embedding-0.6b"\n[rerank]\nprovider = "local"\nmodel = "yuanbao-reranker-0.6b"\n')
        self.write("项目/alpha/待办.md", "# 阿尔法：待办\n\n- 补重试\n- 最相关的一条\n")
        self.commit_all()
        index = self.memoryctl("index")
        self.assertEqual(index.returncode, 0, index.stderr)
        self.model.calls.clear()
        found = json.loads(self.memoryctl("retrieve", "重试", "--json").stdout)
        self.assertTrue(found["semantic"])
        embedded = [call for call in self.model.calls if call["path"] == "/embeddings"]
        self.assertTrue(embedded[0]["body"]["input"][0].startswith("Instruct: "))
        self.assertEqual(embedded[0]["auth"], "Bearer local-key")
        self.assertEqual(embedded[0]["body"]["model"], "embedding")


class DownloadTest(MemoryTestCase):
    def test_parts_are_fetched_in_parallel_checked_and_a_bad_source_is_skipped(self):
        content = os.urandom(3 * 1024 * 1024 + 17)
        corrupt = bytes(reversed(content))

        class Ranged(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                data = corrupt if self.path.startswith("/bad") else content
                start, end = (int(x) for x in self.headers["Range"].removeprefix("bytes=").split("-"))
                body = data[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ranged)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        script = f"""
import sys; sys.path.insert(0, {str(SCRIPTS)!r})
import memory_local as local
model = local.Model("test", "embedding", "测试模型", "test.gguf", {len(content)}, {hashlib.sha256(content).hexdigest()!r},
                    ({base + '/bad/test.gguf'!r}, {base + '/good/test.gguf'!r}), "MIT")
seen = []
local.download(model, lambda done, total: seen.append(done))
print(local.installed(model), seen[-1] == {len(content)})
"""
        env = {**self.env, "no_proxy": "*"}
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", script], capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(result.stdout.split(), ["True", "True"], result.stderr)
        stored = self.root / "state" / "models" / "test.gguf"
        self.assertEqual(stored.read_bytes(), content)
        self.assertEqual(sorted(path.name for path in stored.parent.iterdir()), ["test.gguf"])

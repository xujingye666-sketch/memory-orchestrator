// The API against the real Runtime scripts and a throwaway Git Vault.
import { execFileSync } from "node:child_process";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";
import { config as baseConfig } from "../config.mjs";
import { startMemoryOrchestratorServer } from "../app.mjs";

const sourceRuntime = path.resolve(baseConfig.projectRoot, "..", "runtime");
let root, vault, service;

const git = (...args) => execFileSync("git", ["-C", vault, "-c", "core.quotepath=false", ...args], { encoding: "utf8" });
const read = (rel) => fs.readFile(path.join(vault, rel), "utf8");
const exists = (rel) => fs.access(path.join(vault, rel)).then(() => true, () => false);

async function writeJsonLines(file, lines) {
  await fs.mkdir(path.dirname(file), { recursive: true });
  await fs.writeFile(file, lines.map((line) => JSON.stringify(line)).join("\n") + "\n", "utf8");
}

/** An archived session as the sync writes it: a header with its directory, then the cleaned turns. */
function archive(session, cwd, turns) {
  const [host, id] = session.split(":");
  const file = path.join(root, "state", "archive", host, `${id}.jsonl`);
  return writeJsonLines(file, [{ session, cwd, started: turns[0].at }, ...turns]);
}

async function call(method, endpoint, body) {
  const response = await fetch(service.url + endpoint, {
    method, headers: { "content-type": "application/json", "x-memory-access": service.token },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  return { status: response.status, body: await response.json() };
}

beforeEach(async () => {
  root = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), "记忆统筹 测试-")));
  vault = path.join(root, "vault");
  const files = {
    "项目/README.md": "# 项目归属\n\n| 项目名称 | project_id | 本机目录 | 职责 |\n| --- | --- | --- | --- |\n| 阿尔法 | alpha | D:\\阿尔法 | 测试项目 |\n",
    "项目/alpha/现状.md": "# 阿尔法：现状\n\n- 接口已经接好。\n",
    "项目/alpha/待办.md": "# 阿尔法：待办\n\n- 补重试\n",
    "无归属/现状.md": "# 无归属：现状\n",
    "无归属/待办.md": "# 无归属：待办\n"
  };
  for (const [rel, text] of Object.entries(files)) {
    await fs.mkdir(path.dirname(path.join(vault, rel)), { recursive: true });
    await fs.writeFile(path.join(vault, rel), text, "utf8");
  }
  for (const args of [["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["config", "core.autocrlf", "false"], ["add", "-A"], ["commit", "-qm", "init"]]) git(...args);
  const runtime = path.join(root, "runtime");
  await fs.cp(sourceRuntime, runtime, { recursive: true });
  const configFile = path.join(runtime, "config", "agent-memory.toml");
  await fs.mkdir(path.dirname(configFile), { recursive: true });
  const hosts = path.join(root, "hosts").replaceAll("\\", "/");
  // CI names its Python 3.14; elsewhere the launcher finds it.
  const python = process.env.MEMORY_TEST_PYTHON
    ?? execFileSync("py", ["-3.14", "-X", "utf8", "-c", "import sys; print(sys.executable)"], { encoding: "utf8" }).trim();
  await fs.writeFile(
    configFile,
    `python = "${python.replaceAll("\\", "/")}"\nmemory_root = "${vault.replaceAll("\\", "/")}"\nstate_root = "${path.join(root, "state").replaceAll("\\", "/")}"\n` +
    `claude_home = "${hosts}/claude"\ncodex_home = "${hosts}/codex"\ndsh_home = "${hosts}/dsh"\nantigravity_home = "${hosts}/antigravity"\n`,
    "utf8"
  );
  service = await startMemoryOrchestratorServer({ ...baseConfig, runtimeRoot: runtime, apiToken: undefined, port: 0 });
});

afterEach(async () => {
  await service?.stop();
  await fs.rm(root, { recursive: true, force: true, maxRetries: 3 }).catch(async () => {
    // Git writes its objects read-only.
    execFileSync("attrib", ["-R", path.join(root, "*"), "/S", "/D"]);
    await fs.rm(root, { recursive: true, force: true });
  });
});

test.runIf(process.platform === "win32")("saving 待办 commits it, and the overview reports which items are due", { timeout: 60_000 }, async () => {
  const file = (await call("GET", `/api/file?path=${encodeURIComponent("项目/alpha/待办.md")}`)).body;
  const saved = await call("PUT", "/api/files", { files: [{ path: file.path, revision: file.revision, text: "# 阿尔法：待办\n\n- 补重试\n- [起始日 2999-01-01] 续费\n" }] });
  expect(saved.status, saved.body.error).toBe(200);
  expect(git("log", "-1", "--format=%s")).toContain("save 项目/alpha/待办.md");
  const alpha = (await call("GET", "/api/overview")).body.projects[0];
  expect(alpha.todos.map((todo) => [todo.text, todo.due])).toEqual([["补重试", true], ["续费", false]]);
});

test.runIf(process.platform === "win32")("a refused or stale save leaves the Vault exactly as it was", { timeout: 60_000 }, async () => {
  const file = (await call("GET", `/api/file?path=${encodeURIComponent("项目/alpha/待办.md")}`)).body;
  const refused = await call("PUT", "/api/files", { files: [{ path: file.path, revision: file.revision, text: "# 阿尔法：待办\n\n- [某天 2026-01-01] 写错的条件\n" }] });
  expect(refused.status).toBe(422);
  expect(refused.body.error).toContain("第 3 行");
  expect(await read("项目/alpha/待办.md")).toBe(file.text);
  const stale = await call("PUT", "/api/files", { files: [{ path: file.path, revision: "0000", text: "# 阿尔法：待办\n" }] });
  expect(stale.status).toBe(409);
  expect(git("status", "--porcelain")).toBe("");
});

test.runIf(process.platform === "win32")("projects are created, renamed and removed through the project table", { timeout: 90_000 }, async () => {
  const bad = await call("POST", "/api/projects", { name: "贝塔", id: "Beta", directories: ["D:\\贝塔"], summary: "" });
  expect(bad.status).toBe(422);
  expect(bad.body.error).toContain("project_id");
  expect((await call("POST", "/api/projects", { name: "贝塔", id: "beta", directories: ["D:\\My Projects\\贝塔"], summary: "第二个项目" })).status).toBe(200);
  expect(await read("项目/beta/现状.md")).toBe("# 贝塔：现状\n");
  expect((await call("PUT", "/api/projects", { name: "贝塔二", id: "beta", directories: ["D:\\My Projects\\贝塔", "D:\\贝塔二"], summary: "改了职责" })).status).toBe(200);
  expect(await read("项目/README.md")).toContain("| 贝塔二 | beta | D:\\My Projects\\贝塔；D:\\贝塔二 | 改了职责 |");
  const session = "legacy:log-1a2b3c4d5e6f";
  await archive(session, "D:\\阿尔法", [{ kind: "用户", text: "修好登录超时", at: "2026-10-01T01:00:00+00:00" }]);
  const before = (await call("GET", "/api/overview")).body.projects;
  expect(before.find((project) => project.id === "beta")).toMatchObject({
    directories: ["D:\\My Projects\\贝塔", "D:\\贝塔二"], summary: "改了职责"
  });
  expect(before.find((project) => project.id === "alpha").archived.map((item) => item.session)).toEqual([session]);
  const commits = Number(git("rev-list", "--count", "HEAD"));
  const removed = await call("DELETE", "/api/projects", { id: "alpha" });
  expect(removed.status, removed.body.error).toBe(200);
  expect(await exists("项目/alpha")).toBe(false);
  expect(await read("项目/README.md")).not.toContain("| alpha |");
  expect(Number(git("rev-list", "--count", "HEAD"))).toBe(commits + 1);
  expect(git("status", "--porcelain")).toBe("");
  const projects = (await call("GET", "/api/overview")).body.projects;
  expect(projects.map((project) => project.id)).not.toContain("alpha");
  expect(projects.find((project) => project.id === "unassigned").archived.map((item) => [item.session, item.host])).toEqual([[session, "legacy"]]);
});

test.runIf(process.platform === "win32")("excluded directories are managed from the system API and block conflicting projects", { timeout: 60_000 }, async () => {
  const excludedDir = path.join(root, "temp space");
  const session = "claude:excl1234-5678";
  await archive(session, path.join(excludedDir, "nested"), [{ kind: "用户", text: "临时测试", at: "2026-11-01T01:00:00+00:00" }]);
  expect((await call("POST", "/api/excluded", { directory: excludedDir })).status).toBe(200);
  expect((await call("GET", "/api/system")).body.excluded).toEqual([excludedDir]);
  expect((await call("GET", "/api/overview")).body.projects.find((project) => project.id === "unassigned").archived).toEqual([]);
  const blocked = await call("POST", "/api/projects", { name: "冲突", id: "conflict", directories: [excludedDir], summary: "" });
  expect(blocked.status).toBe(422);
  expect(blocked.body.error).toContain("已被排除");
  expect((await call("DELETE", "/api/excluded", { directory: excludedDir })).status).toBe(200);
  expect((await call("GET", "/api/system")).body.excluded).toEqual([]);
  expect((await call("POST", "/api/projects", { name: "解除冲突", id: "conflict", directories: [excludedDir], summary: "" })).status).toBe(200);
});

test.runIf(process.platform === "win32")("archived sessions can be listed, read, moved and deleted", { timeout: 60_000 }, async () => {
  const session = "claude:abcdefgh-1234";
  await archive(session, "D:\\阿尔法\\子目录", [
    { kind: "用户", text: "修登录超时", at: "2026-11-01T01:00:00+00:00" },
    { kind: "助手", text: "改成三十秒了", at: "2026-11-01T01:05:00+00:00" }
  ]);
  const before = (await call("GET", "/api/overview")).body.projects;
  const alpha = before.find((project) => project.id === "alpha");
  expect(alpha.archived.map((item) => [item.session, item.title, item.host])).toEqual([[session, "修登录超时", "claude"]]);
  const opened = await call("GET", `/api/session?${new URLSearchParams({ session })}`);
  expect(opened.body.entries.map((entry) => entry.text)).toEqual(["修登录超时", "改成三十秒了"]);
  expect((await call("DELETE", "/api/sessions", { session: "" })).status).toBe(422);
  const moved = await call("POST", "/api/sessions/move", { session, project: "unassigned" });
  expect(moved.status, moved.body.error).toBe(200);
  const projects = (await call("GET", "/api/overview")).body.projects;
  expect(projects.find((project) => project.id === "alpha").archived).toEqual([]);
  expect(projects.find((project) => project.id === "unassigned").archived.map((item) => item.session)).toEqual([session]);
  expect((await call("POST", "/api/sessions/move", { session, project: "alpha" })).status).toBe(200);
  const removed = await call("DELETE", "/api/sessions", { session });
  expect(removed.status, removed.body.error).toBe(200);
  const after = (await call("GET", "/api/overview")).body.projects;
  expect(after.find((project) => project.id === "alpha").archived).toEqual([]);
});

test.runIf(process.platform === "win32")("search finds archived sessions and 现状, and accepts queries with special characters", { timeout: 60_000 }, async () => {
  const session = "claude:abcdefgh-5678";
  await archive(session, "D:\\阿尔法", [{ kind: "用户", text: "证书快到期了，部署前续上", at: "2026-11-01T01:00:00+00:00" }]);
  const search = (q) => call("GET", `/api/search?${new URLSearchParams({ q })}`);

  expect((await search("  ")).body).toEqual({ semantic: false, reranked: false, dates: null, results: [], chunks: [] });
  const found = await search("接口已经接好");
  expect(found.status, found.body.error).toBe(200);
  // The test Runtime has no embedding key, so the search says it went by keywords only.
  expect(found.body.semantic).toBe(false);
  expect(found.body.results.map((result) => [result.kind, result.project_id, result.path])).toContainEqual(["现状", "alpha", "项目/alpha/现状.md"]);
  const chunks = (await search("证书")).body.chunks;
  expect(chunks.map((chunk) => [chunk.session, chunk.project_id])).toEqual([[session, "alpha"]]);

  // Shell metacharacters and a leading dash reach the Runtime as typed, not expanded or read as options.
  const quoted = "claude:abcdefgh-9999";
  await archive(quoted, "D:\\阿尔法", [{ kind: "用户", text: "把 PATH 变量清理一下", at: "2026-11-02T01:00:00+00:00" }]);
  const odd = await search("-x \"%PATH%\" & | ^ !x");
  expect(odd.status, odd.body.error).toBe(200);
  expect(odd.body.chunks.map((chunk) => chunk.session)).toEqual([quoted]);
  const help = await search("--help");
  expect(help.status, help.body.error).toBe(200);
  expect(help.body.chunks).toEqual([]);
});

test.runIf(process.platform === "win32")("nested sessions list under their parent, and insights and narrowed search read profiles", { timeout: 60_000 }, async () => {
  const parent = "claude:parent00-0001";
  const child = "codex:child000-0002";
  await archive(parent, "D:\\阿尔法", [
    { kind: "用户", text: "把重构交给 GPT", at: "2026-11-01T01:00:00+00:00" },
    { kind: "技能", text: "codex-delegate", at: "2026-11-01T01:00:01+00:00" },
    { kind: "子会话", text: child, at: "2026-11-01T01:00:02+00:00" }
  ]);
  const file = path.join(root, "state", "archive", "codex", "child000-0002.jsonl");
  await writeJsonLines(file, [
    { session: child, cwd: "C:\\Temp", started: "2026-11-01T01:00:01+00:00", role: "delegate", usage: { models: { "gpt-6": 3 }, tokens: { input: 10, output: 2 } } },
    { kind: "用户", text: "重构登录模块", at: "2026-11-01T01:00:01+00:00" },
    { kind: "文件", text: "D:\\阿尔法\\login.py", at: "2026-11-01T01:00:03+00:00" }
  ]);
  const alpha = (await call("GET", "/api/overview")).body.projects.find((project) => project.id === "alpha");
  expect(alpha.archived.map((item) => [item.session, item.parent, item.role])).toEqual([[child, parent, "delegate"], [parent, "", ""]]);
  const opened = (await call("GET", `/api/session?${new URLSearchParams({ session: parent })}`)).body;
  expect(opened.children).toEqual([{ session: child, role: "delegate", title: "重构登录模块" }]);

  const insights = (await call("GET", "/api/insights?days=0&project=alpha")).body;
  expect(insights.skills).toEqual([{ name: "codex-delegate", count: 1, sessions: 1 }]);
  expect(insights.models).toEqual([{ name: "gpt-6", count: 3, sessions: 1 }]);
  expect(insights.sessions).toEqual({ own: 1, delegate: 1 });

  const search = (params) => call("GET", `/api/search?${new URLSearchParams(params)}`);
  expect((await search({ q: "重构登录" })).body.chunks.map((chunk) => chunk.session)).not.toContain(child);
  const nested = (await search({ q: "重构登录", nested: "true", file: "login.py" })).body.chunks;
  expect(nested.map((chunk) => [chunk.session, chunk.turn])).toEqual([[child, 1]]);
  // A filter value starting with "-" is a value, not an option.
  const dashed = await search({ q: "重构登录", nested: "true", file: "-draft.md" });
  expect([dashed.status, dashed.body.chunks]).toEqual([200, []]);
});

test.runIf(process.platform === "win32")("system status lists the latest archive runs first", { timeout: 60_000 }, async () => {
  const lines = [
    { time: "2026-11-01T01:00:00+00:00", status: "ok", archived: 1, archive_errors: [] },
    { time: "2026-11-02T01:00:00+00:00", status: "crashed", error: "OSError: 磁盘已满", traceback: "Traceback …" },
    { time: "2026-11-03T01:00:00+00:00", status: "ok", archived: 0, archive_errors: [], backup: "failed" },
    { time: "2026-11-04T01:00:00+00:00", status: "ok", archived: 2, archive_errors: ["codex：读取失败"] }
  ];
  await writeJsonLines(path.join(root, "state", "logs", "sync.jsonl"), lines);
  expect((await call("POST", "/api/sync")).status).toBe(200);
  const { status, body } = await call("GET", "/api/system");
  expect(status).toBe(200);
  expect(body.latest).toMatchObject({ archived: 0, archive_errors: [] });
  expect(body.runs).toEqual([...lines].reverse());
});

test.runIf(process.platform === "win32")("sync and rollback endpoints proxy memoryctl cleanly", { timeout: 60_000 }, async () => {
  const synced = await call("POST", "/api/sync");
  expect(synced.status, synced.body.error).toBe(200);
  expect(synced.body.status).toBe("ok");

  const file = await call("GET", "/api/file?path=" + encodeURIComponent("项目/alpha/现状.md"));
  const saved = await call("PUT", "/api/files", {
    files: [{ path: file.body.path, revision: file.body.revision, text: "# 阿尔法：现状\n\n## 环境事实\n\n- 临时误改\n" }]
  });
  expect(saved.status, saved.body.error).toBe(200);

  const preview = await call("GET", "/api/rollback?project=alpha");
  expect(preview.status, preview.body.error).toBe(200);
  expect(preview.body.can_rollback).toBe(true);
  expect(preview.body.files).toHaveLength(1);

  const rolled = await call("POST", "/api/rollback", { id: "alpha", token: preview.body.token });
  expect(rolled.status, rolled.body.error).toBe(200);
  expect(rolled.body.files).toEqual(["项目/alpha/现状.md"]);

  const after = await call("GET", "/api/file?path=" + encodeURIComponent("项目/alpha/现状.md"));
  expect(after.body.text).not.toContain("临时误改");
});

test.runIf(process.platform === "win32")("rejects unauthenticated API requests and a stale rollback preview", { timeout: 60_000 }, async () => {
  expect((await fetch(service.url + "/api/overview")).status).toBe(403);
  expect((await fetch(service.url + "/api/sync", { method: "POST" })).status).toBe(403);
  const rel = "项目/alpha/现状.md";
  const { body: file } = await call("GET", `/api/file?${new URLSearchParams({ path: rel })}`);
  const { body: preview } = await call("GET", "/api/rollback?project=alpha");
  expect(preview.can_rollback).toBe(true);
  const text = "# 阿尔法：现状\n\n## 环境事实\n\n- 另一条已保存的改动。\n";
  const saved = await call("PUT", "/api/files", { files: [{ ...file, text }] });
  expect(saved.status, saved.body.error).toBe(200);
  const beforeRollback = await read(rel);
  const { status } = await call("POST", "/api/rollback", { id: "alpha", token: preview.token });
  expect(status).toBe(409);
  const onDisk = await read(rel);
  expect(onDisk).toBe(beforeRollback);
  const verificationDate = /（核于 \d{4}-\d{2}-\d{2}）(?=\n$)/;
  expect(onDisk).toMatch(verificationDate);
  expect(onDisk.replace(verificationDate, "")).toBe(text);
  const { body: { projects } } = await call("GET", "/api/overview");
  expect(projects.find((project) => project.id === "alpha").state_bytes).toBe(Buffer.byteLength(text, "utf8"));
});

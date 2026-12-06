// The first-run API against the repository's payload, into a throwaway home, user profile and Vault.
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";
import { config as baseConfig } from "../config.mjs";
import { startMemoryOrchestratorServer } from "../app.mjs";

let root, local, service, saved;

async function call(method, endpoint, body) {
  const response = await fetch(service.url + endpoint, {
    method, headers: { "content-type": "application/json", "x-memory-access": service.token },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  return { status: response.status, body: await response.json() };
}

beforeEach(async () => {
  // realpath: a runner's TEMP may be an 8.3 short path, which setup reports in its long form.
  root = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), "记忆统筹 安装-")));
  // The default Runtime home goes under LOCALAPPDATA, which commands must take unquoted.
  local = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), "memory-local-")));
  saved = { USERPROFILE: process.env.USERPROFILE, LOCALAPPDATA: process.env.LOCALAPPDATA };
  process.env.USERPROFILE = path.join(root, "user");
  process.env.LOCALAPPDATA = local;
  await fs.mkdir(path.join(root, "user", ".claude"), { recursive: true });
  service = await startMemoryOrchestratorServer({
    ...baseConfig, port: 0, apiToken: "", scheduleTask: false, runtimeRoot: "", settingsPath: path.join(root, "settings.json")
  });
});

afterEach(async () => {
  await service.stop();
  Object.assign(process.env, saved);
  await fs.rm(root, { recursive: true, force: true });
  await fs.rm(local, { recursive: true, force: true });
});

test.runIf(process.platform === "win32")("installs from the payload, then reads and changes retrieval and checks itself", async () => {
  const before = await call("GET", "/api/setup");
  expect(before.status).toBe(200);
  expect(before.body.installed).toBe(false);
  expect(before.body.home).toBe(path.join(local, "memory-orchestrator"));
  expect(before.body.available.claude).toBe(true);

  const vault = path.join(root, "我的 记忆库");
  const installed = await call("POST", "/api/setup", { vault, hosts: ["claude"] });
  expect(installed.status, JSON.stringify(installed.body)).toBe(200);
  expect(installed.body.hosts).toEqual(["claude"]);
  await expect(fs.access(path.join(vault, "项目", "README.md"))).resolves.toBeUndefined();
  expect(JSON.parse(await fs.readFile(path.join(root, "settings.json"), "utf8")).runtimeHome).toBe(path.join(local, "memory-orchestrator"));
  const settings = JSON.parse(await fs.readFile(path.join(root, "user", ".claude", "settings.json"), "utf8"));
  expect(JSON.stringify(settings.hooks)).toContain("memory_hooks.py");

  const after = await call("GET", "/api/setup");
  expect(after.body).toMatchObject({ installed: true, vault, hosts: ["claude"] });

  const retrieval = await call("GET", "/api/retrieval");
  expect(retrieval.body.embedding.provider).toBe("off");
  expect(retrieval.body.local.models.map((model) => model.id)).toContain("qwen3-embedding-0.6b");
  const changed = await call("PUT", "/api/retrieval", { embedding: { provider: "api", url: "https://api.siliconflow.cn/v1/embeddings",
    model: "Qwen/Qwen3-Embedding-0.6B", api_key: "test-key" } });
  expect(changed.status, JSON.stringify(changed.body)).toBe(200);
  expect(changed.body.embedding).toMatchObject({ provider: "api", has_key: true });

  const overview = await call("GET", "/api/overview");
  expect(overview.status).toBe(200);
  const doctor = await call("POST", "/api/doctor");
  expect(doctor.body.problems.join("\n")).toContain("task:AgentMemorySync");

  const repaired = await call("POST", "/api/repair", {});
  expect(repaired.status, JSON.stringify(repaired.body)).toBe(200);
  expect(repaired.body.changed).toEqual([]);
}, 120_000);

test.runIf(process.platform === "win32")("a repair after an update that fails is reported and logged, and tried again next start", async () => {
  const settingsPath = path.join(root, "updated", "settings.json");
  await fs.mkdir(path.dirname(settingsPath));
  await fs.writeFile(settingsPath, JSON.stringify({ appVersion: "0.0.1" }), "utf8");
  // A home with nothing installed: the repair cannot run there.
  const updated = await startMemoryOrchestratorServer({
    ...baseConfig, port: 0, apiToken: "", scheduleTask: false, runtimeRoot: path.join(root, "home"), settingsPath
  });
  try {
    const response = await fetch(updated.url + "/api/setup", { headers: { "x-memory-access": updated.token } });
    expect((await response.json()).repair_error).not.toBe("");
    expect(await fs.readFile(path.join(root, "updated", "repair-errors.log"), "utf8")).toContain(`0.0.1 → ${baseConfig.appVersion}`);
    expect(JSON.parse(await fs.readFile(settingsPath, "utf8")).appVersion).toBe("0.0.1");
  } finally {
    await updated.stop();
  }
});

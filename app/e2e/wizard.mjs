// A new user's first run on a clean Windows machine: the packaged app's wizard installs the memory system with
// the recommended local models, then the installation checks itself and a Claude Code hook answers from it.
// Usage: node e2e/wizard.mjs <path to the packaged 记忆统筹.exe> <directory for screenshots>
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { chromium } from "playwright-core";

const [executable, shots] = process.argv.slice(2);
if (!executable || !shots) throw new Error("usage: node e2e/wizard.mjs <exe> <screenshot dir>");
// The check installs into this machine's own profile, as a user would, and creates its AgentMemorySync scheduled
// task: only a throwaway CI machine is clean enough.  (Electron does not start with USERPROFILE pointed elsewhere.)
if (!process.env.CI) throw new Error("run this only on a throwaway CI machine");
fs.mkdirSync(shots, { recursive: true });

// Claude Code and Codex as setup finds them: their folders in the profile.
const user = os.homedir();
for (const tool of [".claude", ".codex"]) fs.mkdirSync(path.join(user, tool), { recursive: true });
const env = process.env;
const vault = path.join(user, "Documents", "我的 记忆库");

// Started as a user would, with Chromium's debugging port to drive its window; Playwright's own Electron launcher
// attaches a Node inspector, which a packaged app does not take.
const port = 9333;
let browser;
const app = spawn(executable, [`--remote-debugging-port=${port}`, "--enable-logging"], { env: { ...env, ELECTRON_ENABLE_LOGGING: "1" } });
let output = "";
app.stdout.on("data", (chunk) => { output += chunk; });
app.stderr.on("data", (chunk) => { output += chunk; });
app.on("exit", (code) => { if (!browser) console.error(`the app exited with ${code} before it could be driven:\n${output}`); });
for (let tries = 0; !browser; tries++) {
  browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`).catch((reason) => {
    if (tries > 120 || app.exitCode !== null) throw reason;
    return new Promise((resolve) => setTimeout(resolve, 1000));
  });
}
const pages = () => browser.contexts().flatMap((context) => context.pages()).filter((candidate) => candidate.url().startsWith("http://127.0.0.1"));
for (let tries = 0; !pages().length; tries++) {
  if (tries > 120) throw new Error("the app opened no window");
  await new Promise((resolve) => setTimeout(resolve, 1000));
}
const page = pages()[0];
let step = 0;
const shot = async (name) => page.screenshot({ path: path.join(shots, `${String(++step).padStart(2, "0")}-${name}.png`) });
const button = (name) => page.getByRole("button", { name, exact: true });

try {
  await button("下一步").waitFor({ timeout: 120_000 });
  await shot("start");
  await button("下一步").click();

  await page.locator("input.input").fill(vault);
  await shot("vault");
  await button("下一步").click();

  for (const name of ["Claude Code", "Codex"]) {
    if (!(await page.getByLabel(name).isChecked())) throw new Error(`${name} was found but not ticked`);
  }
  await shot("hosts");
  await button("安装").click();

  await page.getByRole("heading", { name: "语义检索" }).waitFor({ timeout: 300_000 });
  await page.getByText("本地模型").first().waitFor();
  await shot("retrieval");
  await button("保存").click();
  // Downloading 1.3 GB of models and timing this machine; report where it stands while it runs.
  const done = page.getByRole("heading", { name: "都准备好了" });
  const failed = page.locator(".error-text");
  const status = page.locator(".apply-progress");
  for (let waited = 0; !(await done.isVisible()); waited += 15) {
    if (await failed.isVisible()) throw new Error(`retrieval setup failed: ${await failed.innerText()}`);
    if (waited > 2400) throw new Error("retrieval setup took over 40 minutes");
    if (await status.isVisible()) console.log(await status.innerText());
    await page.waitForTimeout(15_000);
  }
  await shot("done");
  await button("开始使用").click();

  await page.getByRole("button", { name: /系统/ }).first().click();
  await page.getByRole("heading", { name: "检索" }).waitFor({ timeout: 60_000 });
  await button("体检").click();
  // The doctor's own verdict sits under its 体检 heading; the page shows other verdicts before it finishes.
  const verdict = page.locator(".section", { has: page.getByRole("heading", { name: "体检" }) }).locator(".verdict");
  await verdict.waitFor({ timeout: 180_000 });
  await shot("system");
  if (await verdict.evaluate((node) => node.classList.contains("bad"))) throw new Error(`doctor found problems: ${await page.locator("main").innerText()}`);
  const embedding = page.locator(".settings .row", { hasText: "语义向量" });
  await embedding.waitFor({ timeout: 60_000 });
  const chosen = await embedding.innerText();
  if (!chosen.includes("Qwen3-Embedding")) throw new Error(`local embedding not in use: ${chosen}`);
  console.log(`retrieval: ${chosen.replace(/\s+/g, " ")}; ${(await page.locator(".settings .row", { hasText: "重排" }).innerText()).replace(/\s+/g, " ")}`);
} catch (reason) {
  await shot("failure").catch(() => {});
  throw reason;
} finally {
  await browser.close();
  spawnSync("taskkill", ["/PID", String(app.pid), "/T", "/F"]);
}

// The hook Claude Code runs on a new session's first message, exactly as setup wrote it into its settings.
const settings = JSON.parse(fs.readFileSync(path.join(user, ".claude", "settings.json"), "utf8"));
const hook = settings.hooks.UserPromptSubmit.flatMap((group) => group.hooks).find((item) => item.args?.some((arg) => arg.includes("memory_hooks.py")));
const answer = spawnSync(hook.command, hook.args, {
  env, encoding: "utf8", timeout: 60_000,
  input: JSON.stringify({ session_id: "e2e-first-run", cwd: user, prompt: "帮我看看这个项目接下来要做什么", hook_event_name: "UserPromptSubmit" })
});
if (answer.status !== 0 || !answer.stdout.includes("现状")) {
  throw new Error(`the Claude Code hook did not inject the memory (exit ${answer.status}):\n${answer.stdout}\n${answer.stderr}`);
}
console.log("first run passed");
const memoryctl = hook.args.find((arg) => arg.includes("memory_hooks.py")).replace("memory_hooks.py", "memoryctl.py");
spawnSync(hook.command, ["-X", "utf8", memoryctl, "--actor", "human", "models", "stop"], { env, timeout: 60_000 });

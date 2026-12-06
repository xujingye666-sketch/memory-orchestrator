// Installing and repairing the memory system, and choosing and fetching its models: all through memoryctl.
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import fs from "node:fs/promises";
import path from "node:path";
import { MemoryError } from "./memory.mjs";
import { memoryctlCommand, outputOf, runMemoryctl, runProcess } from "./process.mjs";

/** memoryctl from the payload, which works before anything is installed. */
async function runPayload(config, args, options = {}) {
  const python = [path.join(config.payloadRoot, "python", "python.exe"), path.join(config.payloadRoot, "vendor", "python", "python.exe")]
    .find((candidate) => existsSync(candidate));
  if (!python) throw new MemoryError(`程序自带的 Python 不见了（${config.payloadRoot}），请重新安装记忆统筹`, 500);
  return runProcess(python, [path.join(config.payloadRoot, "runtime", "scripts", "memoryctl.py"), ...args], { timeoutMs: 600_000, ...options });
}

function parsed(result, action) {
  if (!result.ok) throw new MemoryError(`${action}失败：\n${outputOf(result)}`, 422);
  try {
    return JSON.parse(result.stdout);
  } catch {
    throw new MemoryError(`${action}返回了无法识别的结果`, 500);
  }
}

async function readSettings(settingsPath) {
  try {
    return JSON.parse(await fs.readFile(settingsPath, "utf8"));
  } catch {
    return {};
  }
}

async function remember(config, values) {
  const saved = await readSettings(config.settingsPath);
  await fs.mkdir(path.dirname(config.settingsPath), { recursive: true });
  await fs.writeFile(config.settingsPath, JSON.stringify({ ...saved, ...values }, null, 2), "utf8");
}

/**
 * Whether Git runs.  One the wizard just installed is on the new PATH, which this process does not see, so its usual
 * folders are tried and added to this process's PATH, which memoryctl inherits.
 */
async function findGit() {
  const works = async () => Boolean((await runProcess("git", ["--version"], { timeoutMs: 15_000 }).catch(() => null))?.ok);
  if (await works()) return true;
  const folders = [process.env.ProgramFiles, process.env["ProgramFiles(x86)"], process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA, "Programs")]
    .filter(Boolean).map((root) => path.join(root, "Git", "cmd"));
  const found = folders.find((folder) => existsSync(path.join(folder, "git.exe")));
  if (!found) return false;
  process.env.PATH = `${found}${path.delimiter}${process.env.PATH ?? ""}`;
  return works();
}

export async function setupInfo(config) {
  const home = config.runtimeRoot ? ["--home", config.runtimeRoot] : [];
  const info = parsed(await runPayload(config, ["setup-info", ...home], { timeoutMs: 60_000 }), "读取安装状态");
  config.runtimeRoot = info.home;
  const git = await findGit();
  return { ...info, git, app_version: config.appVersion };
}

async function applySetup(config, hosts, vault) {
  const installing = vault !== undefined;
  const args = ["setup", "--home", config.runtimeRoot];
  if (installing) args.push("--vault", vault);
  args.push("--json");
  // Tests and development leave the machine's scheduled task alone.
  if (config.scheduleTask === false) args.push("--no-task");
  if (Array.isArray(hosts)) args.push("--hosts", hosts.map(String).join(","));
  const report = parsed(await runPayload(config, args), installing ? "安装" : "修复安装");
  await remember(config, { ...(installing ? { runtimeHome: config.runtimeRoot } : {}), appVersion: config.appVersion });
  return report;
}

export async function install(config, { vault, hosts }) {
  if (typeof vault !== "string" || !vault.trim()) throw new MemoryError("请选择记忆库放在哪个目录");
  return applySetup(config, hosts, vault.trim());
}

/** Bring the home up to this app's payload and rewire the hosts it chose; what the app does after an update. */
export function repair(config, hosts) {
  return applySetup(config, hosts);
}

/** Repair once after the app was updated, so the hooks run the Runtime the new version brought. */
export async function repairAfterUpdate(config) {
  const saved = await readSettings(config.settingsPath);
  if (!saved.appVersion || saved.appVersion === config.appVersion) return null;
  const started = new Date();
  try {
    return await repair(config);
  } catch (reason) {
    // The window may be gone by the time anyone asks why the hooks still run the old Runtime; it is retried next start.
    const line = `${started.toISOString()} ${saved.appVersion} → ${config.appVersion}, ${Math.round((Date.now() - started) / 1000)} 秒：${reason instanceof Error ? reason.message : String(reason)}\n`;
    await fs.appendFile(path.join(path.dirname(config.settingsPath), "repair-errors.log"), line, "utf8").catch(() => {});
    throw reason;
  }
}

export async function installGit() {
  // winget is part of Windows 10 1809+ and 11; it installs Git for Windows from its official release.
  const result = await runProcess("winget", ["install", "--id", "Git.Git", "-e", "--silent", "--accept-package-agreements",
    "--accept-source-agreements"], { timeoutMs: 1_200_000 }).catch((reason) => ({ ok: false, exitCode: -1, stdout: "", stderr: String(reason) }));
  if (!result.ok) throw new MemoryError(`自动安装 Git 没成功，请从 https://git-scm.com/download/win 下载安装后重新打开记忆统筹：\n${outputOf(result)}`, 422);
  return { message: "Git 已安装" };
}

const memoryctl = async (config, args, action, options = {}) =>
  parsed(await runMemoryctl(config.runtimeRoot, ["--actor", "human", ...args], { timeoutMs: 120_000, ...options }), action);

export const retrieval = (config) => memoryctl(config, ["retrieval"], "读取检索设置");
export const setRetrieval = (config, choice) => memoryctl(config, ["retrieval", "set"], "保存检索设置", { stdin: JSON.stringify(choice ?? {}) });
export const calibrate = (config) => memoryctl(config, ["retrieval", "calibrate"], "校准", { timeoutMs: 1_800_000 });
export const probe = (config) => memoryctl(config, ["models", "probe"], "测速", { timeoutMs: 900_000 });

export async function doctor(config) {
  // Exit 1 lists problems; it is a finished check, not a failed request.
  const result = await runMemoryctl(config.runtimeRoot, ["--actor", "human", "doctor", "--json"], { timeoutMs: 120_000 });
  try {
    return JSON.parse(result.stdout);
  } catch {
    return { ok: false, problems: [outputOf(result)] };
  }
}

// One model download at a time; the page polls its progress.
let download = null;

export async function startDownload(config, { id }) {
  if (download?.state === "running") throw new MemoryError("已有模型正在下载", 409);
  const { python, script } = await memoryctlCommand(config.runtimeRoot);
  const job = { id: String(id ?? ""), state: "running", done: 0, total: 0, error: "" };
  download = job;
  const child = spawn(python, [script, "--actor", "human", "models", "download", job.id], {
    env: { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" }, windowsHide: true, stdio: ["ignore", "pipe", "pipe"]
  });
  let pending = "";
  let errors = "";
  child.stdout.on("data", (chunk) => {
    pending += chunk.toString("utf8");
    const lines = pending.split("\n");
    pending = lines.pop() ?? "";
    for (const line of lines) {
      try {
        Object.assign(job, JSON.parse(line));
      } catch { /* a partial line */ }
    }
  });
  child.stderr.on("data", (chunk) => { errors += chunk.toString("utf8"); });
  child.on("error", (reason) => Object.assign(job, { state: "failed", error: String(reason) }));
  child.on("close", (code) => Object.assign(job, code === 0 ? { state: "done" } : { state: "failed", error: errors.trim() || `退出码 ${code}` }));
  return job;
}

export const downloadStatus = () => download ?? { state: "idle" };

import { spawn } from "node:child_process";
import { readFile } from "node:fs/promises";
import path from "node:path";

function collect(stream, limit) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    stream.on("data", (chunk) => {
      size += chunk.length;
      if (size > limit) {
        reject(new Error("命令输出超过上限"));
        return;
      }
      chunks.push(chunk);
    });
    stream.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    stream.on("error", reject);
  });
}

export async function runProcess(command, args, options = {}) {
  const child = spawn(command, args, {
    cwd: options.cwd,
    env: { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8", ...options.env },
    windowsHide: true,
    shell: false,
    stdio: ["pipe", "pipe", "pipe"]
  });
  const input = new Promise((resolve, reject) => {
    child.stdin.on("error", (error) => {
      // A failed child can exit before consuming input. Retain its own error output.
      if (error.code === "EPIPE" || error.code === "ERR_STREAM_DESTROYED") resolve();
      else reject(error);
    });
    child.stdin.end(options.stdin, resolve);
  });

  const timeoutMs = options.timeoutMs ?? 30_000;
  const maxOutputBytes = options.maxOutputBytes ?? 4 * 1024 * 1024;
  const timer = setTimeout(() => child.kill(), timeoutMs);
  const [stdout, stderr, exitCode] = await Promise.all([
    collect(child.stdout, maxOutputBytes),
    collect(child.stderr, maxOutputBytes),
    new Promise((resolve, reject) => {
      child.on("error", reject);
      child.on("close", resolve);
    }),
    input
  ]).catch((error) => { child.kill(); throw error; }).finally(() => clearTimeout(timer));
  return { ok: exitCode === 0, exitCode, stdout, stderr };
}

/**
 * The interpreter and script that run the Runtime's memoryctl, as memoryctl.cmd does but without cmd in between:
 * cmd would expand %VAR% and read ^ & | in free text such as a search query.
 */
export async function memoryctlCommand(runtimeRoot) {
  const configFile = path.join(runtimeRoot, "config", "agent-memory.toml");
  const configText = await readFile(configFile, "utf8");
  const python = /^\s*python\s*=\s*"([^"]+)"/m.exec(configText)?.[1]?.replaceAll("\\\\", "\\");
  if (!python) throw new Error(`${configFile} 里没有 python = "..." 这一行`);
  return { python, script: path.join(runtimeRoot, "scripts", "memoryctl.py") };
}

export async function runMemoryctl(runtimeRoot, args, options = {}) {
  const { python, script } = await memoryctlCommand(runtimeRoot);
  return runProcess(python, [script, ...args], options);
}

/** What a finished process said, for showing to the user: its output, then its errors. */
export function outputOf(result) {
  return [result.stdout, result.stderr].map((text) => text.replaceAll("\r\n", "\n").trim()).filter(Boolean).join("\n") || `退出码 ${result.exitCode}`;
}

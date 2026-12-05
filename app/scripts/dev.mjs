import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import path from "node:path";
import { readFileSync } from "node:fs";
import { randomBytes } from "node:crypto";

const require = createRequire(import.meta.url);

// Node refuses to spawn .cmd shims without a shell, so run Vite's JS entry with this Node binary.
function viteEntry() {
  const manifestPath = require.resolve("vite/package.json");
  const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
  return path.join(path.dirname(manifestPath), manifest.bin.vite);
}

const processes = [];

function launch(command, args, env = {}) {
  const child = spawn(command, args, {
    cwd: process.cwd(),
    env: { ...process.env, ...env },
    stdio: "inherit",
    windowsHide: true,
    shell: false
  });
  processes.push(child);
  child.on("exit", (code) => {
    if (code && code !== 0) shutdown(code);
  });
  return child;
}

let stopping = false;
function shutdown(code = 0) {
  if (stopping) return;
  stopping = true;
  for (const child of processes) child.kill();
  setTimeout(() => process.exit(code), 100).unref();
}

const token = randomBytes(32).toString("hex");
launch(process.execPath, ["server/index.mjs"], { MEMORY_ORCHESTRATOR_API_TOKEN: token });
launch(process.execPath, [viteEntry()]);
console.log(`打开记忆统筹开发页：http://127.0.0.1:5174/#access=${token}`);

process.on("SIGINT", () => shutdown(0));
process.on("SIGTERM", () => shutdown(0));

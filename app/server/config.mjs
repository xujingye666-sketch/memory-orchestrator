import { readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const projectRoot = path.resolve(import.meta.dirname, "..");
// What setup installs from: the packaged app's resources/payload (set by desktop/main.mjs), or this repository.
const payloadRoot = path.resolve(process.env.MEMORY_ORCHESTRATOR_PAYLOAD ?? path.join(projectRoot, ".."));
// The wizard's choice of Runtime home outlives the app's own installation directory.
const settingsPath = process.env.MEMORY_ORCHESTRATOR_SETTINGS
  ?? path.join(process.env.APPDATA ?? path.join(os.homedir(), "AppData", "Roaming"), "memory-orchestrator", "settings.json");

function savedSettings() {
  try {
    return JSON.parse(readFileSync(settingsPath, "utf8"));
  } catch {
    return {};
  }
}

export const config = {
  projectRoot,
  payloadRoot,
  settingsPath,
  // The Runtime home: its config names the Vault, the state paths and the Python that runs memoryctl.  Before the
  // first install memoryctl picks it (setupInfo fills it in).
  runtimeRoot: process.env.MEMORY_ORCHESTRATOR_RUNTIME ?? savedSettings().runtimeHome ?? "",
  scheduleTask: process.env.MEMORY_ORCHESTRATOR_NO_TASK !== "1",
  appVersion: JSON.parse(readFileSync(path.join(projectRoot, "package.json"), "utf8")).version,
  staticRoot: path.resolve(process.env.MEMORY_ORCHESTRATOR_STATIC_ROOT ?? path.join(projectRoot, "dist")),
  host: "127.0.0.1",
  apiToken: process.env.MEMORY_ORCHESTRATOR_API_TOKEN,
  port: Number(process.env.MEMORY_ORCHESTRATOR_PORT ?? 41731),
  maxBodyBytes: 2 * 1024 * 1024
};

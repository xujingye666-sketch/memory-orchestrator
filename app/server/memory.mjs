// Runtime owns the Vault location, file revisions and transactions.
import { outputOf, runMemoryctl } from "./process.mjs";

export class MemoryError extends Error {
  constructor(message, status = 400) {
    super(message);
    this.status = status;
  }
}

/** Forward Runtime rejections and version conflicts to the editor. */
async function memoryctl(config, args, action, options) {
  const result = await runMemoryctl(config.runtimeRoot, ["--actor", "human", ...args], { cwd: config.runtimeRoot, timeoutMs: 120_000, ...options });
  if (!result.ok) throw new MemoryError(`${action}失败：\n${outputOf(result)}`, result.exitCode === 3 ? 409 : 422);
  return result.stdout.trim();
}

async function memoryctlJson(config, args, action, options) {
  const output = await memoryctl(config, args, action, options);
  try {
    return JSON.parse(output);
  } catch {
    throw new MemoryError(`${action}返回了无法识别的结果`, 500);
  }
}

export const overview = (config) => memoryctlJson(config, ["overview"], "读取记忆");

export const readFile = (config, rel) => memoryctlJson(config, ["read-file", "--", rel], "读取记忆文件");
export const saveFiles = async (config, files) => ({
  message: await memoryctl(config, ["save", "--stdin-json"], "保存", { stdin: JSON.stringify(files ?? null) })
});

function rowArgs({ id, name, directories, summary }) {
  const dirs = Array.isArray(directories) ? directories.map((item) => String(item ?? "")).filter((item) => item.trim()) : [];
  const args = [String(id ?? ""), "--name", String(name ?? "")];
  for (const dir of dirs.length ? dirs : [""]) args.push("--dir", dir);
  if (summary !== undefined && summary !== null) args.push("--summary", String(summary));
  return args;
}

export const createProject = async (config, input) => ({ message: await memoryctl(config, ["add-project", ...rowArgs(input)], "新建项目") });
export const updateProject = async (config, input) => ({ message: await memoryctl(config, ["update-project", ...rowArgs(input)], "更新项目") });
export const removeProject = async (config, { id }) => ({ message: await memoryctl(config, ["remove-project", String(id ?? "")], "移除项目") });
export const excludeDirectory = async (config, { directory }) => ({ message: await memoryctl(config, ["exclude", String(directory ?? "")], "排除目录") });
export const includeDirectory = async (config, { directory }) => ({ message: await memoryctl(config, ["include", String(directory ?? "")], "恢复目录记忆") });

// A long session's transcript can pass the default output limit.
export const readSession = (config, session) => memoryctlJson(config, ["show-session", String(session ?? "")], "读取会话", { maxOutputBytes: 64 * 1024 * 1024 });
export const deleteSession = async (config, { session }) => ({ message: await memoryctl(config, ["delete-archive", String(session ?? "")], "删除会话") });
export const moveSession = async (config, { session, project }) => ({
  message: await memoryctl(config, ["move-session", String(project ?? ""), "--session", String(session ?? "")], "改归属")
});
export const syncSessions = (config) => memoryctlJson(config, ["sync", "--quick", "--json"], "同步会话");
export const rollbackPreview = (config, projectId) => memoryctlJson(config, ["rollback", String(projectId ?? ""), "--dry-run", "--json"], "预览回滚");
export function rollbackProject(config, { id, token }) {
  if (typeof token !== "string" || !/^[a-f0-9]{64}$/.test(token)) {
    throw new MemoryError("请重新打开回滚预览", 409);
  }
  return memoryctlJson(config, ["rollback", "--expect", token, "--json", "--", String(id ?? "")], "回滚改动");
}

export async function search(config, query, filters = {}) {
  if (!query.trim()) return { semantic: false, reranked: false, dates: null, results: [], chunks: [] };
  // --name=value, so a value starting with "-" is not read as an option.
  const narrowing = ["host", "skill", "file", "model"].flatMap((name) => filters[name] ? [`--${name}=${filters[name]}`] : []);
  if (filters.nested) narrowing.push("--nested");
  return memoryctlJson(config, ["retrieve", "--json", "--limit", "20", ...narrowing, "--", query], "搜索");
}

export function insights(config, days, project) {
  const period = Number.parseInt(String(days ?? "0"), 10);
  const args = ["insights", "--days", String(Number.isFinite(period) && period > 0 ? period : 0)];
  if (project) args.push(`--project-id=${project}`);
  return memoryctlJson(config, args, "读取统计");
}

export const systemStatus = (config) => memoryctlJson(config, ["system"], "读取系统状态");
export const archiveIntegrity = (config) => memoryctlJson(config, ["archive-integrity"], "检查存档");

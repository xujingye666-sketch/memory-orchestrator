import type { SessionRole, Tokens } from "./types";

export const ROLE_NAMES: Record<Exclude<SessionRole, "">, string> = { subagent: "子代理", delegate: "委派任务", side: "侧边对话" };

const HOST_NAMES: Record<string, string> = { claude: "Claude", codex: "Codex", antigravity: "Antigravity", dsh: "DSH", legacy: "旧日志" };

export const hostName = (host: string) => HOST_NAMES[host] ?? host;

export const totalTokens = (tokens: Tokens) => (tokens.input ?? 0) + (tokens.cached ?? 0) + (tokens.output ?? 0);

/** A token count as people read large numbers in Chinese. */
export const tokenCount = (count = 0) => count >= 1e8 ? `${(count / 1e8).toFixed(1)} 亿` : count >= 1e4 ? `${(count / 1e4).toFixed(1)} 万` : String(count);

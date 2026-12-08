import type { SessionRole } from "./types";

export const ROLE_NAMES: Record<Exclude<SessionRole, "">, string> = { subagent: "子代理", delegate: "委派任务", side: "侧边对话" };

/** A token count as people read large numbers in Chinese. */
export const tokenCount = (count = 0) => count >= 1e8 ? `${(count / 1e8).toFixed(1)} 亿` : count >= 1e4 ? `${(count / 1e4).toFixed(1)} 万` : String(count);

// legacy: the old 日志 files, converted into archived sessions.
const NAMES: Record<string, string> = { claude: "Claude", codex: "Codex", antigravity: "Antigravity", dsh: "DSH", legacy: "旧日志" };

export const hostName = (host: string) => NAMES[host] ?? host;

export function HostTag({ host }: { host: string }) {
  return host ? <span className={`host-tag ${host}`}>{hostName(host)}</span> : null;
}

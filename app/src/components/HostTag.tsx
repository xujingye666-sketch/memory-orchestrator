import { hostName } from "../format";

export function HostTag({ host }: { host: string }) {
  return host ? <span className={`host-tag ${host}`}>{hostName(host)}</span> : null;
}

import { useEffect, useState } from "react";
import type { DesktopUpdate } from "../types";

/** A new release on GitHub: the desktop shell downloads it on request and restarts into it; the memory stays. */
export function UpdateBanner() {
  const [update, setUpdate] = useState<DesktopUpdate | null>(null);
  useEffect(() => { window.memoryDesktop?.onUpdate(setUpdate); }, []);
  if (!update) return null;
  return (
    <div className="update-banner" role="status">
      {update.state === "available" ? (
        <>
          <span>记忆统筹 {update.version} 已发布</span>
          <button type="button" className="button primary" onClick={() => window.memoryDesktop?.installUpdate()}>升级并重启</button>
          <button type="button" className="button ghost" onClick={() => setUpdate(null)}>以后再说</button>
        </>
      ) : update.state === "downloading" ? (
        <span>正在下载 {update.version}：{Math.round(update.percent ?? 0)}%</span>
      ) : (
        <span>{update.version} 已下载，正在重启…</span>
      )}
    </div>
  );
}

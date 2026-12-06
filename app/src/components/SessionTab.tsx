import { memo, useEffect, useState } from "react";
import { ArrowClockwise, Trash } from "@phosphor-icons/react";
import { api, errorText, minute } from "../api";
import { useAction } from "../useAction";
import { useSessionSync } from "../useSessionSync";
import type { ArchivedSession, Project, SessionEntry } from "../types";
import { Dialog } from "./Dialog";
import { HostTag } from "./HostTag";
import { MarkdownView } from "./MarkdownView";

type Props = { project: Project; projects: Project[]; selected?: string; onSelect: (session: string) => void; onChanged: () => Promise<void> };

export function SessionTab({ project, projects, selected, onSelect, onChanged }: Props) {
  const { note: syncNote, busy: syncing, error: syncError, sync } = useSessionSync(onChanged);
  const current = project.archived.find((item) => item.session === selected) ?? project.archived[0];
  const syncBar = (
    <>
      <div className="sync-bar">
        <button type="button" className="button ghost" onClick={sync} disabled={syncing}>
          <ArrowClockwise size={16} />{syncing ? "正在同步…" : "立即同步"}
        </button>
        {syncNote ? <span className="muted">{syncNote}</span> : null}
      </div>
      {syncError ? <p className="error-text">{syncError}</p> : null}
    </>
  );
  if (!current) {
    return (
      <div>
        {syncBar}
        <p className="empty">这个项目还没有存档的会话。后台每 15 分钟会把新会话存到这里。</p>
      </div>
    );
  }
  return (
    <div className="split">
      <div className="session-pane">
        {syncBar}
        <ul className="rows session-list" aria-label="会话">
          {project.archived.map((item) => (
            <li key={item.session}>
              <button type="button" className={`row tall${item.session === current.session ? " selected" : ""}`} aria-current={item.session === current.session ? "true" : undefined} onClick={() => onSelect(item.session)}>
                <span className="row-title">{item.title}</span>
                <span className="row-line">
                  <span className="row-date">{item.last_active.slice(0, 10)}</span>
                  <span className="row-turns">{item.turns} 轮</span>
                  <HostTag host={item.host} />
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <SessionReader key={current.session} item={current} projectId={project.id} projects={projects} onChanged={onChanged} />
    </div>
  );
}

type ReaderProps = {
  item: ArchivedSession;
  projectId: string;
  projects: readonly Pick<Project, "id" | "name">[];
  onChanged: () => Promise<void>;
};

function SessionReader({ item, projectId, projects, onChanged }: ReaderProps) {
  const [entries, setEntries] = useState<SessionEntry[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [confirming, setConfirming] = useState(false);
  const { busy, error, setError, run } = useAction();
  useEffect(() => {
    let current = true;
    api.session(item.session).then(
      (found) => { if (current) { setEntries(found.entries); setLoadError(""); } },
      (reason) => { if (current) setLoadError(errorText(reason)); }
    );
    return () => { current = false; };
  }, [item.session, item.last_active]);
  const remove = () => run(async () => {
    await api.deleteSession(item.session);
    setConfirming(false);
    await onChanged();
  });
  const move = (target: string) => run(async () => {
    await api.moveSession(item.session, target);
    await onChanged();
  });
  return (
    <article className="session-reader">
      <div className="toolbar">
        <span className="muted">{minute(item.started)} 开始 · <HostTag host={item.host} /> · 最后活动 {minute(item.last_active)}</span>
        <span className="actions">
          <select className="input" value={projectId} onChange={(event) => move(event.target.value)} disabled={busy}
            aria-label="会话归属" title="改归其他项目">
            {projects.map((option) => <option key={option.id} value={option.id}>{option.name}</option>)}
          </select>
          <button type="button" className="button ghost danger-text" onClick={() => { setError(""); setConfirming(true); }} disabled={busy}><Trash size={16} />删除</button>
        </span>
      </div>
      {error && !confirming ? <p className="error-text" role="alert">{error}</p> : null}
      {loadError ? <p className="error-text">{loadError}</p> : entries ? <Transcript entries={entries} /> : <p className="muted">正在读取…</p>}
      <Dialog open={confirming} title="删除这个会话？" busy={busy} error={error} submitLabel="删除" danger onSubmit={remove} onClose={() => setConfirming(false)}>
        <p>「{item.title}」会移出原始存档，文件进回收站。</p>
        <p className="muted">如果这个会话之后再有新内容，还会重新存档。</p>
      </Dialog>
    </article>
  );
}

const isTalk = (entry: SessionEntry) => entry.kind === "用户" || entry.kind === "助手";

/** The conversation in order, with each run of commands and errors folded between the messages. */
const Transcript = memo(function Transcript({ entries }: { entries: SessionEntry[] }) {
  const blocks: (SessionEntry | SessionEntry[])[] = [];
  for (const entry of entries) {
    const last = blocks.at(-1);
    if (isTalk(entry)) blocks.push(entry);
    else if (Array.isArray(last)) last.push(entry);
    else blocks.push([entry]);
  }
  return (
    <div className="transcript">
      {blocks.map((block, index) => Array.isArray(block) ? <Evidence key={index} entries={block} />
        : block.kind === "用户" ? <p key={index} className="turn-user">{block.text}</p>
          : <MarkdownView key={index} content={block.text} />)}
    </div>
  );
});

function Evidence({ entries }: { entries: SessionEntry[] }) {
  const errors = entries.filter((entry) => entry.kind === "报错").length;
  const commands = entries.length - errors;
  return (
    <details>
      <summary>{[commands ? `${commands} 条命令` : "", errors ? `${errors} 个报错` : ""].filter(Boolean).join("，")}</summary>
      <pre className="output">{entries.map((entry) => entry.kind === "报错" ? `报错：${entry.text}` : entry.text).join("\n")}</pre>
    </details>
  );
}

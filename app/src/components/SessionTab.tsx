import { memo, useEffect, useMemo, useState } from "react";
import { ArrowClockwise, CaretDown, CaretRight, Trash } from "@phosphor-icons/react";
import { api, errorText, minute } from "../api";
import { useAction } from "../useAction";
import { useSessionSync } from "../useSessionSync";
import { ROLE_NAMES, tokenCount, totalTokens } from "../format";
import type { ArchivedSession, Project, SessionDetail, SessionEntry } from "../types";
import { Dialog } from "./Dialog";
import { HostTag } from "./HostTag";
import { MarkdownView } from "./MarkdownView";

type Props = { project: Project; projects: Project[]; selected?: string; onSelect: (session: string) => void; onChanged: () => Promise<void> };

/** The project's sessions as a tree: each session the user had, with what it started nested under it. */
function sessionTree(archived: ArchivedSession[]) {
  const known = new Set(archived.map((item) => item.session));
  const children = new Map<string, ArchivedSession[]>();
  const parents = new Map<string, string>();
  for (const item of archived) {
    if (!item.parent || !known.has(item.parent)) continue;
    parents.set(item.session, item.parent);
    const siblings = children.get(item.parent);
    if (siblings) siblings.push(item);
    else children.set(item.parent, [item]);
  }
  for (const list of children.values()) list.sort((a, b) => a.started.localeCompare(b.started));
  return { roots: archived.filter((item) => !parents.has(item.session)), children, parents };
}

export function SessionTab({ project, projects, selected, onSelect, onChanged }: Props) {
  const { note: syncNote, busy: syncing, error: syncError, sync } = useSessionSync(onChanged);
  const tree = useMemo(() => sessionTree(project.archived), [project.archived]);
  const current = project.archived.find((item) => item.session === selected) ?? tree.roots[0];
  const [open, setOpen] = useState<Set<string>>(new Set());
  // The selected session shows with every session above it opened.
  useEffect(() => {
    const above: string[] = [];
    for (let at = current ? tree.parents.get(current.session) : undefined; at; at = tree.parents.get(at)) above.push(at);
    if (above.length) setOpen((was) => new Set([...was, ...above]));
  }, [current, tree]);
  const below = (session: string, seen = new Set([session])): number =>
    (tree.children.get(session) ?? []).filter((child) => !seen.has(child.session) && seen.add(child.session))
      .reduce((total, child) => total + 1 + below(child.session, seen), 0);
  const toggle = (session: string) => setOpen((was) => {
    const next = new Set(was);
    if (!next.delete(session)) next.add(session);
    return next;
  });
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
  const row = (item: ArchivedSession, depth: number) => {
    const nested = tree.children.get(item.session) ?? [];
    const expanded = open.has(item.session);
    return (
      <li key={item.session}>
        <div className={`session-row${item.session === current.session ? " selected" : ""}`} style={{ paddingLeft: depth * 20 }}>
          {nested.length ? (
            <button type="button" className="icon-button tree-toggle" onClick={() => toggle(item.session)} aria-expanded={expanded}
              aria-label={`${expanded ? "收起" : "展开"} ${nested.length} 个子会话`} title={`${nested.length} 个子会话`}>
              {expanded ? <CaretDown size={14} /> : <CaretRight size={14} />}
            </button>
          ) : <span className="tree-spacer" />}
          <button type="button" className="row tall" aria-current={item.session === current.session ? "true" : undefined} onClick={() => onSelect(item.session)}>
            <span className="row-title">{item.title}</span>
            <span className="row-line">
              {item.role ? <span className="row-role">{ROLE_NAMES[item.role]}</span> : null}
              <span className="row-date">{item.last_active.slice(0, 10)}</span>
              <span className="row-turns">{item.turns} 轮</span>
              {nested.length ? <span className="row-turns">{nested.length} 个子会话</span> : null}
              <HostTag host={item.host} />
            </span>
          </button>
        </div>
        {nested.length && expanded ? <ul>{nested.map((child) => row(child, depth + 1))}</ul> : null}
      </li>
    );
  };
  return (
    <div className="split">
      <div className="session-pane">
        {syncBar}
        <ul className="rows session-list" aria-label="会话">{tree.roots.map((item) => row(item, 0))}</ul>
      </div>
      <SessionReader key={current.session} item={current} nested={below(current.session)} projectId={project.id} projects={projects}
        onSelect={onSelect} onChanged={onChanged} />
    </div>
  );
}

type ReaderProps = {
  item: ArchivedSession;
  nested: number;  // sessions under it at any depth, which deleting it takes along
  projectId: string;
  projects: readonly Pick<Project, "id" | "name">[];
  onSelect: (session: string) => void;
  onChanged: () => Promise<void>;
};

function SessionReader({ item, nested, projectId, projects, onSelect, onChanged }: ReaderProps) {
  const [detail, setDetail] = useState<SessionDetail | null>(null);
  const [loadError, setLoadError] = useState("");
  const [confirming, setConfirming] = useState(false);
  const { busy, error, setError, run } = useAction();
  useEffect(() => {
    let current = true;
    api.session(item.session).then(
      (found) => { if (current) { setDetail(found); setLoadError(""); } },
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
        <span className="muted">
          {item.role ? <>{ROLE_NAMES[item.role]} · </> : null}{minute(item.started)} 开始 · <HostTag host={item.host} /> · 最后活动 {minute(item.last_active)}
        </span>
        <span className="actions">
          {item.parent ? (
            <button type="button" className="button ghost" onClick={() => onSelect(item.parent)}>回到上级会话</button>
          ) : (
            <select className="input" value={projectId} onChange={(event) => move(event.target.value)} disabled={busy}
              aria-label="会话归属" title="改归其他项目">
              {projects.map((option) => <option key={option.id} value={option.id}>{option.name}</option>)}
            </select>
          )}
          <button type="button" className="button ghost danger-text" onClick={() => { setError(""); setConfirming(true); }} disabled={busy}><Trash size={16} />删除</button>
        </span>
      </div>
      {detail ? <Profile detail={detail} /> : null}
      {error && !confirming ? <p className="error-text" role="alert">{error}</p> : null}
      {loadError ? <p className="error-text">{loadError}</p> : detail ? <Transcript entries={detail.entries} /> : <p className="muted">正在读取…</p>}
      <Dialog open={confirming} title="删除这个会话？" busy={busy} error={error} submitLabel="删除" danger onSubmit={remove} onClose={() => setConfirming(false)}>
        <p>「{item.title}」{nested ? `和它下面的 ${nested} 个子会话` : ""}会移出原始存档，文件进回收站。</p>
        <p className="muted">如果这个会话之后再有新内容，还会重新存档。</p>
      </Dialog>
    </article>
  );
}

/** One quiet line on what the session used and changed; the files open into their paths. */
function Profile({ detail }: { detail: SessionDetail }) {
  const models = Object.keys(detail.models ?? {});
  const skills = Object.keys(detail.skills ?? {});
  const files = detail.files ?? [];
  const tokens = totalTokens(detail.tokens ?? {});
  const parts = [
    models.length ? models.join("、") : "",
    tokens ? `Token ${tokenCount(tokens)}` : "",
    skills.length ? `技能 ${skills.join("、")}` : "",
    detail.children?.length ? `${detail.children.length} 个子会话` : ""
  ].filter(Boolean);
  if (!parts.length && !files.length) return null;
  return (
    <div className="session-profile">
      {parts.length ? <p className="muted">{parts.join(" · ")}</p> : null}
      {files.length ? (
        <details>
          <summary>改了 {files.length} 个文件</summary>
          <ul className="file-list">{files.map((path) => <li key={path} className="mono">{path}</li>)}</ul>
        </details>
      ) : null}
    </div>
  );
}

const isTalk = (entry: SessionEntry) => entry.kind === "用户" || entry.kind === "助手";
const LABELS: Partial<Record<SessionEntry["kind"], string>> = { 报错: "报错：", 技能: "技能：", 文件: "改动：", 子会话: "委派：" };

/** The conversation in order, with each run of commands, errors, skills and changed files folded between the messages. */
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
  const counts: Partial<Record<SessionEntry["kind"], number>> = {};
  const skills: string[] = [];
  for (const { kind, text } of entries) {
    counts[kind] = (counts[kind] ?? 0) + 1;
    if (kind === "技能") skills.push(text);
  }
  const { "命令": commands, "报错": errors, "文件": files, "子会话": delegates } = counts;
  const summary = [
    commands ? `${commands} 条命令` : "",
    errors ? `${errors} 个报错` : "",
    files ? `改了 ${files} 个文件` : "",
    skills.length ? `用了 ${skills.join("、")}` : "",
    delegates ? `委派了 ${delegates} 个任务` : ""
  ].filter(Boolean).join("，");
  return (
    <details>
      <summary>{summary}</summary>
      <pre className="output">{entries.map((entry) => `${LABELS[entry.kind] ?? ""}${entry.text}`).join("\n")}</pre>
    </details>
  );
}

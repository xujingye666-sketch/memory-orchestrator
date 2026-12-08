import { useRef, useState } from "react";
import { ArrowCounterClockwise, PencilSimple, Trash } from "@phosphor-icons/react";
import { api, errorText, minute } from "../api";
import { useAction } from "../useAction";
import { UNASSIGNED, type Project, type ProjectTab, type RollbackFile, type RollbackPlan, type View } from "../types";
import { Dialog } from "./Dialog";
import { HostTag } from "./HostTag";
import { ProjectDialog } from "./ProjectDialog";
import { SessionTab } from "./SessionTab";
import { StateTab } from "./StateTab";
import { TodoTab } from "./TodoTab";

type Props = {
  project: Project;
  projects: Project[];
  view: Extract<View, { page: "project" }>;
  maxBytes: number;
  onNavigate: (view: View) => void;
  onChanged: () => Promise<void>;
  onDirty: (dirty: boolean) => void;
};

type DiffLine = { kind: "del" | "add"; text: string };

/** Minimal LCS line diff showing what rollback removes (-) from current and restores (+) from before. */
function diffLines(afterText: string | null, beforeText: string | null): DiffLine[] {
  const a = afterText ? afterText.replace(/\n$/, "").split("\n") : [];
  const b = beforeText ? beforeText.replace(/\n$/, "").split("\n") : [];
  const dp = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const result: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) { i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) result.push({ kind: "del", text: a[i++] });
    else result.push({ kind: "add", text: b[j++] });
  }
  while (i < a.length) result.push({ kind: "del", text: a[i++] });
  while (j < b.length) result.push({ kind: "add", text: b[j++] });
  return result;
}

function RollbackDiff({ file }: { file: RollbackFile }) {
  const lines = diffLines(file.after, file.before);
  const name = file.path.split("/").at(-1) ?? file.path;
  return (
    <div className="diff-block">
      <div className="diff-title">
        <strong>{name}</strong>
        <span className="muted">{file.before === null ? "将删除此文件" : "将恢复到上一版"}</span>
      </div>
      <pre className="diff-box">
        {lines.map((line, index) => (
          <div key={index} className={`diff-line diff-${line.kind}`}>
            {line.kind === "del" ? "- " : "+ "}{line.text}
          </div>
        ))}
      </pre>
    </div>
  );
}

export function ProjectPage({ project, projects, view, maxBytes, onNavigate, onChanged, onDirty }: Props) {
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [rollbackOpen, setRollbackOpen] = useState(false);
  const [plan, setPlan] = useState<RollbackPlan | null>(null);
  const [loadingPlan, setLoadingPlan] = useState(false);
  const rollbackReq = useRef(0);
  const { busy, error, setError, run } = useAction();
  const editable = project.id !== UNASSIGNED;
  const tabs: [ProjectTab, string, number | null][] = [
    ["state", "现状", null],
    ["todo", "待办", project.todos.length],
    ["sessions", "会话", project.archived.filter((item) => !item.parent).length]
  ];

  const remove = () => run(async () => {
    await api.removeProject(project.id);
    await onChanged();
    onNavigate({ page: "overview" });
  });

  const openRollback = async () => {
    const req = ++rollbackReq.current;
    setError("");
    setPlan(null);
    setLoadingPlan(true);
    setRollbackOpen(true);
    try {
      const next = await api.rollbackPreview(project.id);
      if (rollbackReq.current === req) setPlan(next);
    } catch (reason) {
      if (rollbackReq.current === req) setError(errorText(reason));
    } finally {
      if (rollbackReq.current === req) setLoadingPlan(false);
    }
  };

  const closeRollback = () => {
    rollbackReq.current++;
    setLoadingPlan(false);
    setRollbackOpen(false);
  };

  const confirmRollback = () => run(async () => {
    if (!plan?.can_rollback) return;
    await api.rollback(project.id, plan.token);
    setRollbackOpen(false);
    await onChanged();
  });

  return (
    <div className="page">
      <header className="page-header">
        <div className="page-title">
          <h1>{project.name}</h1>
          <div className="actions">
            <button type="button" className="button ghost danger-text" onClick={() => void openRollback()}>
              <ArrowCounterClockwise size={16} />回滚上次改动
            </button>
            {editable ? (
              <>
                <button type="button" className="button ghost" onClick={() => setEditing(true)}><PencilSimple size={16} />编辑项目</button>
                <button type="button" className="button ghost danger-text" onClick={() => { setError(""); setRemoving(true); }}><Trash size={16} />移除</button>
              </>
            ) : null}
          </div>
        </div>
        {editable ? (
          <div className="page-meta-group">
            <p className="muted page-meta">
              <code>{project.id}</code>
              {project.summary ? <span>{project.summary}</span> : null}
            </p>
            {(project.directories ?? []).length ? (
              <ul className="page-dirs" aria-label="本机目录">
                {(project.directories ?? []).map((dir) => <li key={dir} className="mono">{dir}</li>)}
              </ul>
            ) : null}
          </div>
        ) : (
          <p className="muted page-meta"><span>不属于任何项目的工作，以及从已移除项目并入的内容</span></p>
        )}
        <div className="tabs" role="tablist">
          {tabs.map(([tab, label, count]) => (
            <button key={tab} type="button" role="tab" aria-selected={view.tab === tab} className={view.tab === tab ? "active" : ""}
              onClick={() => onNavigate({ page: "project", id: project.id, tab })}>
              {label}{count !== null ? <span className="tab-count">{count}</span> : null}
            </button>
          ))}
        </div>
      </header>
      <div className="page-body">
        {view.tab === "state" ? <StateTab project={project} maxBytes={maxBytes} onSaved={onChanged} onDirty={onDirty} />
          : view.tab === "todo" ? <TodoTab project={project} onSaved={onChanged} onDirty={onDirty} />
            : <SessionTab project={project} projects={projects} selected={view.session} onSelect={(session) => onNavigate({ ...view, session })} onChanged={onChanged} />}
      </div>

      {editing ? <ProjectDialog project={project} onClose={() => setEditing(false)} onSaved={async () => { setEditing(false); await onChanged(); }} /> : null}
      <Dialog open={removing} title={`移除「${project.name}」？`} busy={busy} error={error} submitLabel="移除项目" danger
        onSubmit={remove} onClose={() => setRemoving(false)}>
        <p>它的 {project.archived.length} 个会话会归入「无归属」；现状、待办和项目表里的这一行会删掉。</p>
        <p className="muted">如果现状里还有用得上的内容，请先手动挪到无归属的现状中。被删掉的文件，日后都能从 Vault 的 Git 历史里找回。</p>
      </Dialog>
      <Dialog open={rollbackOpen} title={`回滚「${project.name}」的上次改动？`} busy={busy || loadingPlan} error={error}
        submitLabel={plan?.can_rollback ? "确认回滚" : ""} danger wide onSubmit={confirmRollback} onClose={closeRollback}>
        {loadingPlan ? <p className="muted">正在检查上次改动…</p>
          : plan && !plan.can_rollback ? <p>{plan.reason}</p>
            : plan ? (
              <>
                <p className="muted">
                  改动时间 {minute(plan.committed_at)}
                  {plan.actor === "human" ? " · 手动修改" : plan.actor === "manual" ? " · Git 提交" : null}
                </p>
                {plan.session ? (
                  <div className="rollback-session">
                    <div className="row-line">
                      <HostTag host={plan.session.host} />
                      <strong>{plan.session.title || plan.session.short_id}</strong>
                    </div>
                    <p className="muted">
                      {plan.session.archived
                        ? "这场会话已经存档，回滚后存档会移入回收站，相关搜索记录也会一并清空。"
                        : "这场会话尚未存档，回滚后会跳过它目前的内容，之后不再自动存入。"}
                    </p>
                  </div>
                ) : null}
                {plan.files.map((file) => <RollbackDiff key={file.path} file={file} />)}
                <p className="muted">原工具里的聊天记录不会被删除；现状和待办也都能在 Vault 的 Git 历史中找回。</p>
              </>
            ) : null}
      </Dialog>
    </div>
  );
}

import { useState } from "react";
import { api } from "../api";
import { useAction } from "../useAction";
import type { Project } from "../types";
import { Dialog } from "./Dialog";

type Props = { project?: Project; onClose: () => void; onSaved: (id: string) => Promise<void> };

/**
 * A row of the project table: a new project, or the name and directories of an existing one (its id never changes).
 * Render it only while open: the fields start from `project` once, so a reload meanwhile keeps what was typed.
 */
export function ProjectDialog({ project, onClose, onSaved }: Props) {
  const [name, setName] = useState(project?.name ?? "");
  const [id, setId] = useState(project?.id ?? "");
  const [detail, setDetail] = useState(project?.detail ?? "");
  const { busy, error, run } = useAction();

  const submit = () => run(async () => {
    const fields = { name, id, detail };
    await (project ? api.updateProject(fields) : api.createProject(fields));
    await onSaved(id);
  });

  return (
    <Dialog open title={project ? "编辑项目" : "新建项目"} busy={busy} error={error} submitLabel={project ? "保存" : "新建"} onSubmit={submit} onClose={onClose}>
      <label className="field">
        <span>项目名称</span>
        <input className="input" value={name} onChange={(event) => setName(event.target.value)} required />
      </label>
      <label className="field">
        <span>project_id</span>
        <input className="input mono" value={id} onChange={(event) => setId(event.target.value)} disabled={Boolean(project)} required pattern="[a-z0-9][a-z0-9\-]*" />
        <small>{project ? "创建后不能改：目录名和会话归属都以它为准" : "只能用小写字母、数字和连字符，它也是 Vault 里的目录名"}</small>
      </label>
      <label className="field">
        <span>本机目录与职责</span>
        <input className="input" value={detail} onChange={(event) => setDetail(event.target.value)} placeholder="D:\项目目录；这个项目负责什么" required />
        <small>开头填写绝对路径，多个路径之间用「；」隔开，路径中不能包含空格；在这些目录下开启的会话都会归入本项目</small>
      </label>
    </Dialog>
  );
}

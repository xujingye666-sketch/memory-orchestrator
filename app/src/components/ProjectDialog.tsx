import { useState } from "react";
import { Plus, X } from "@phosphor-icons/react";
import { api } from "../api";
import { useAction } from "../useAction";
import type { Project } from "../types";
import { Dialog } from "./Dialog";
import { DirectoryInput } from "./DirectoryInput";

type Props = { project?: Project; onClose: () => void; onSaved: (id: string) => Promise<void> };

/**
 * A row of the project table: a new project, or the name, directories and summary of an existing one (its id never changes).
 * Render it only while open: the fields start from `project` once, so a reload meanwhile keeps what was typed.
 */
export function ProjectDialog({ project, onClose, onSaved }: Props) {
  const [name, setName] = useState(project?.name ?? "");
  const [id, setId] = useState(project?.id ?? "");
  const [directories, setDirectories] = useState(project?.directories?.length ? project.directories : [""]);
  const [summary, setSummary] = useState(project?.summary ?? "");
  const { busy, error, run } = useAction();

  const updateDir = (index: number, value: string) =>
    setDirectories((current) => current.map((item, idx) => (idx === index ? value : item)));

  const removeDir = (index: number) =>
    setDirectories((current) => (current.length > 1 ? current.filter((_, idx) => idx !== index) : [""]));

  const submit = () => run(async () => {
    const fields = { name, id, directories, summary };
    await (project ? api.updateProject(fields) : api.createProject(fields));
    await onSaved(id);
  });

  return (
    <Dialog open wide title={project ? "编辑项目" : "新建项目"} busy={busy} error={error} submitLabel={project ? "保存" : "新建"} onSubmit={submit} onClose={onClose}>
      <label className="field">
        <span>项目名称</span>
        <input className="input" value={name} onChange={(event) => setName(event.target.value)} required />
      </label>
      <label className="field">
        <span>project_id</span>
        <input className="input mono" value={id} onChange={(event) => setId(event.target.value)} disabled={Boolean(project)} required pattern="[a-z0-9][a-z0-9\-]*" />
        <small>{project ? "创建后不能改：目录名和会话归属都以它为准" : "只能用小写字母、数字和连字符，它也是记忆库里的目录名"}</small>
      </label>
      <div className="field">
        <span>本机目录</span>
        <div className="dir-list">
          {directories.map((dir, index) => (
            <DirectoryInput key={index} value={dir} onChange={(value) => updateDir(index, value)}
              placeholder="D:\项目目录" required={index === 0} label={`本机目录 ${index + 1}`}>
              {directories.length > 1 ? (
                <button type="button" className="icon-button" aria-label="删除这条目录" title="删除这条目录" onClick={() => removeDir(index)}>
                  <X size={16} />
                </button>
              ) : null}
            </DirectoryInput>
          ))}
          <button type="button" className="button ghost add-dir" onClick={() => setDirectories((current) => [...current, ""])}>
            <Plus size={16} />添加目录
          </button>
        </div>
        <small>在这些目录下开启的会话都会归入本项目；换目录时会自动保留仍有存档的旧目录</small>
      </div>
      <label className="field">
        <span>职责</span>
        <input className="input" value={summary} onChange={(event) => setSummary(event.target.value)} placeholder="这个项目负责什么（选填）" />
      </label>
    </Dialog>
  );
}

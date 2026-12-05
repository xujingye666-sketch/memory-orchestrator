import { useState } from "react";
import { PencilSimple } from "@phosphor-icons/react";
import { api } from "../api";
import { useAction } from "../useAction";
import { useMemoryFile } from "../useMemoryFile";
import type { MemoryFile, Project } from "../types";
import { normalizeDesktopState, stateBytes } from "../state";
import { MarkdownView } from "./MarkdownView";
import { TextEditor } from "./TextEditor";

type Props = { project: Project; maxBytes: number; onSaved: () => Promise<void>; onDirty: (dirty: boolean) => void };

export function StateTab({ project, maxBytes, onSaved, onDirty }: Props) {
  const { file, error: loadError, reload } = useMemoryFile(`${project.dir}/现状.md`, project);
  // The draft is saved against the revision it started from, so a re-read meanwhile cannot hide someone else's change.
  const [draft, setDraft] = useState<{ base: MemoryFile; text: string } | null>(null);
  const { busy, error, setError, run } = useAction();

  if (loadError) return <p className="error-text">{loadError}</p>;
  if (!file) return <p className="muted">正在读取…</p>;

  const close = () => {
    setDraft(null);
    onDirty(false);
  };
  const save = (current: { base: MemoryFile; text: string }) => run(async () => {
    await api.save(current.base, current.text);
    close();
    await Promise.all([reload(), onSaved()]);
  });

  const size = stateBytes(draft ? normalizeDesktopState(draft.text) : (file.text ?? ""));
  const over = size > maxBytes;
  const sizeLabel = (
    <span className={over ? "warning-text" : "muted"}>
      {size} / {maxBytes} 字节{over ? `，超出 ${size - maxBytes} 字节，删掉已完成或已不成立的内容` : ""}
    </span>
  );

  if (draft) {
    return <TextEditor label="现状全文" hint={sizeLabel} value={draft.text} busy={busy} error={error}
      onChange={(text) => { setDraft({ ...draft, text }); onDirty(true); }} onSave={() => save(draft)} onCancel={close} />;
  }

  return (
    <div className="reader">
      <div className="toolbar">
        {file.text === null ? <span className="muted">还没有现状</span> : sizeLabel}
        <button type="button" className="button" onClick={() => { setError(""); setDraft({ base: file, text: file.text ?? `# ${project.name}：现状\n\n` }); }}>
          <PencilSimple size={16} />{file.text === null ? "新建" : "编辑"}
        </button>
      </div>
      {file.text?.replace(/^# .*$/m, "").trim()
        ? <MarkdownView content={file.text} skipTitle />
        : <p className="empty">还没有现状。主模型会在项目有了值得记下的事实后写下，你也可以现在自己写。</p>}
    </div>
  );
}

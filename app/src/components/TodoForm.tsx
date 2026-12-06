import { useEffect, useState } from "react";
import { KINDS, sameTodoFields, type TodoFields } from "../todo";
import type { TodoKind } from "../types";

const KIND_LABELS: Record<TodoKind, string> = { "": "每次开场", "起始日": "从某天起", "话题": "提到某些词时" };

type Props = {
  initial: TodoFields;
  busy: boolean;
  submitLabel: string;
  onSubmit: (item: TodoFields) => void;
  onCancel: () => void;
  /** Told whether the fields now differ from `initial`. */
  onDirty: (dirty: boolean) => void;
};

/** One 待办 with its injection condition. */
export function TodoForm({ initial, busy, submitLabel, onSubmit, onCancel, onDirty }: Props) {
  const [kind, setKind] = useState<TodoKind>(initial.kind);
  const [text, setText] = useState(initial.text);
  const [date, setDate] = useState(initial.kind === "起始日" ? initial.value : "");
  const [topics, setTopics] = useState(initial.kind === "话题" ? initial.value : "");

  const value = kind === "起始日" ? date : kind === "话题" ? topics.trim() : "";
  const draft = { kind, value, text: text.trim() };
  const ready = draft.text && (kind === "" || value);
  const dirty = !sameTodoFields(initial, draft);
  useEffect(() => { onDirty(dirty); }, [dirty, onDirty]);

  return (
    <form className="todo-form" onSubmit={(event) => {
      event.preventDefault();
      if (ready && !busy) onSubmit({ ...draft, text: draft.text.replaceAll("\n", " ") });
    }}>
      <input className="input" value={text} onChange={(event) => setText(event.target.value)} placeholder="填写要做的事，并写明完成条件" aria-label="待办正文" autoFocus readOnly={busy} />
      <div className="todo-condition">
        <select className="input" value={kind} onChange={(event) => setKind(event.target.value as TodoKind)} aria-label="触发条件" disabled={busy}>
          {KINDS.map((option) => <option key={option} value={option}>{KIND_LABELS[option]}</option>)}
        </select>
        {kind === "起始日" ? <input className="input" type="date" value={date} onChange={(event) => setDate(event.target.value)} aria-label="起始日" readOnly={busy} /> : null}
        {kind === "话题" ? <input className="input" value={topics} onChange={(event) => setTopics(event.target.value)} placeholder="多个关键词用、分隔" aria-label="话题关键词" readOnly={busy} /> : null}
        <div className="actions">
          <button type="button" className="button" onClick={onCancel} disabled={busy}>取消</button>
          <button type="submit" className="button primary" disabled={!ready || busy}>{busy ? "正在保存…" : submitLabel}</button>
        </div>
      </div>
    </form>
  );
}

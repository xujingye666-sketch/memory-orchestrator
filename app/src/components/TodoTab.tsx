import { useEffect, useRef, useState } from "react";
import { Check, DotsSixVertical, FileText, PencilSimple, Plus, WarningCircle } from "@phosphor-icons/react";
import { api } from "../api";
import { describeCondition, parseTodoFile, reviseTodo, serializeTodoFile, todoLine, type TodoItem } from "../todo";
import { useAction } from "../useAction";
import { useMemoryFile } from "../useMemoryFile";
import type { MemoryFile, Project } from "../types";
import { TextEditor } from "./TextEditor";
import { TodoForm } from "./TodoForm";

type Props = { project: Project; onSaved: () => Promise<void>; onDirty: (dirty: boolean) => void };
type Editor =
  | { mode: number | "new"; base: MemoryFile }
  | { mode: "raw"; base: MemoryFile; text: string };

export function TodoTab({ project, onSaved, onDirty }: Props) {
  const { file: current, error: loadError, reload } = useMemoryFile(`${project.dir}/待办.md`, project);
  // While an editor is open, everything works on the file as it was when it opened, so a re-read
  // meanwhile cannot shift indexes or hide someone else's change (the save then fails instead).
  const [editor, setEditor] = useState<Editor | null>(null);
  const [dragged, setDragged] = useState<number | null>(null);
  const { busy, error, setError, run } = useAction();
  // Rows are keyed by position, so after a keyboard move the focus is sent after the item it moved.
  const handles = useRef<(HTMLButtonElement | null)[]>([]);
  const [focusRequest, setFocusRequest] = useState<{ index: number } | null>(null);
  useEffect(() => {
    if (focusRequest) handles.current[focusRequest.index]?.focus();
  }, [focusRequest]);

  const file = editor?.base ?? current;
  if (loadError) return <p className="error-text">{loadError}</p>;
  if (!file) return <p className="muted">正在读取…</p>;

  const fileText = file.text ?? `# ${project.name}：待办\n`;
  const open = (mode: Editor["mode"]) => {
    setEditor(mode === "raw" ? { mode, base: file, text: fileText } : { mode, base: file });
    setError("");
  };
  const close = () => {
    setEditor(null);
    onDirty(false);
    setError("");
  };
  const write = (text: string) => run(async () => {
    await api.save(file, text);
    close();
    await Promise.all([reload(), onSaved()]);
  });
  if (editor?.mode === "raw") {
    return <TextEditor label="待办全文" value={editor.text} busy={busy} error={error}
      hint={<span className="muted">每条占一行，格式为「- 正文」，条件写在开头，例如 [起始日 2026-11-01]、[话题 部署、上线]</span>}
      onChange={(text) => { setEditor({ ...editor, text }); onDirty(true); }} onSave={() => write(editor.text)} onCancel={close} />;
  }

  const parsed = parseTodoFile(fileText);
  if (!parsed) {
    return (
      <div className="reader">
        <p className="notice warning"><WarningCircle size={16} aria-hidden="true" />有几行不是规范的待办，只能整篇编辑：{project.todo_errors.join("；")}</p>
        <button type="button" className="button" onClick={() => open("raw")}><FileText size={16} />整篇编辑</button>
      </div>
    );
  }

  const { heading, items } = parsed;
  const due = new Map(project.todos.map((todo) => [todo.line, todo.due]));
  const mode = editor?.mode;
  // While a save runs or a form is open, other actions would build on a stale order or drop what was typed.
  const locked = busy || editor !== null;
  const commit = (next: TodoItem[]) => write(serializeTodoFile(heading, next));
  const move = async (from: number, to: number) => {
    if (locked || to < 0 || to >= items.length || from === to) return false;
    const reordered = [...items];
    reordered.splice(to, 0, ...reordered.splice(from, 1));
    return commit(reordered);
  };

  return (
    <div className="reader">
      <div className="toolbar">
        <button type="button" className="button ghost" onClick={() => open("raw")} disabled={locked}><FileText size={16} />整篇编辑</button>
      </div>
      {project.todo_errors.length ? <p className="notice warning"><WarningCircle size={16} aria-hidden="true" />{project.todo_errors.join("；")}</p> : null}
      {error ? <p className="error-text" role="alert">{error}</p> : null}
      {items.length ? (
        <ul className="rows" aria-busy={busy}>
          {items.map((item, index) => mode === index ? (
            <li key={index} className="todo-editing">
              <TodoForm initial={item} busy={busy} submitLabel="保存" onDirty={onDirty}
                onSubmit={(next) => commit(items.map((old, at) => at === index ? reviseTodo(old, next) : old))} onCancel={close} />
            </li>
          ) : (
            <li key={index} className={`todo-row${dragged === index ? " dragging" : ""}`}
              draggable={!locked} onDragStart={() => setDragged(index)} onDragEnd={() => setDragged(null)}
              onDragOver={(event) => event.preventDefault()} onDrop={() => { if (dragged !== null) void move(dragged, index); setDragged(null); }}>
              <button type="button" className="handle" aria-label="按 Alt+上下方向键调整顺序" title="拖动或按 Alt+上下方向键即可调整顺序"
                ref={(element) => { handles.current[index] = element; }}
                onKeyDown={async (event) => {
                  if (!event.altKey) return;
                  const offset = event.key === "ArrowUp" ? -1 : event.key === "ArrowDown" ? 1 : 0;
                  if (!offset) return;
                  event.preventDefault();
                  const to = index + offset;
                  if (await move(index, to)) setFocusRequest({ index: to });
                }}><DotsSixVertical size={16} /></button>
              <span className="row-main">{item.text}</span>
              <span className="row-meta">{describeCondition(item)}</span>
              <TodoStatus item={item} due={due.get(todoLine(item)) ?? false} />
              <span className="row-actions">
                <button type="button" className="icon-button" onClick={() => open(index)} aria-label={`编辑：${item.text}`} title="编辑" disabled={locked}><PencilSimple size={16} /></button>
                <button type="button" className="icon-button" onClick={() => commit(items.filter((_, at) => at !== index))} aria-label={`完成并删除：${item.text}`} title="完成（删除此条）" disabled={locked}><Check size={16} /></button>
              </span>
            </li>
          ))}
        </ul>
      ) : <p className="empty">目前没有待办。你说过之后要做的事、还没做完的工作，以及要等别人处理或继续观察的事，都会记在这里。</p>}
      {mode === "new" ? (
        <TodoForm initial={{ kind: "", value: "", text: "" }} busy={busy} submitLabel="添加" onDirty={onDirty}
          onSubmit={(item) => commit([...items, item])} onCancel={close} />
      ) : (
        <button type="button" className="button add-button" onClick={() => open("new")} disabled={locked}><Plus size={16} />添加待办</button>
      )}
    </div>
  );
}

function TodoStatus({ item, due }: { item: TodoItem; due: boolean }) {
  if (item.kind === "话题") return <span className="status">随话题</span>;
  return due ? <span className="status due">已到</span> : <span className="status">等待中</span>;
}

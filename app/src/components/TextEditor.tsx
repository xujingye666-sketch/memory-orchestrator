import type { ReactNode } from "react";

type Props = {
  label: string;
  hint: ReactNode;
  value: string;
  busy: boolean;
  error: string;
  onChange: (value: string) => void;
  onSave: () => void;
  onCancel: () => void;
};

/** Whole-file Markdown editing: hint, 取消 / 保存 (also Ctrl+S), the refusal reason, then the text. */
export function TextEditor({ label, hint, value, busy, error, onChange, onSave, onCancel }: Props) {
  return (
    <div className="editor">
      <div className="toolbar">
        {hint}
        <div className="actions">
          <button type="button" className="button" onClick={onCancel} disabled={busy}>取消</button>
          <button type="button" className="button primary" onClick={onSave} disabled={busy}>{busy ? "正在保存…" : "保存"}</button>
        </div>
      </div>
      {error ? <p className="error-text" role="alert">{error}</p> : null}
      <textarea className="text-editor" value={value} spellCheck={false} aria-label={label}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "s" && (event.ctrlKey || event.metaKey)) {
            event.preventDefault();
            if (!busy) onSave();
          }
        }} />
    </div>
  );
}

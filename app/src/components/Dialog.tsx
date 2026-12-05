import { useEffect, useLayoutEffect, useRef, type FormEvent, type ReactNode } from "react";

type Props = {
  open: boolean;
  title: string;
  busy: boolean;
  error: string;
  submitLabel?: string;
  danger?: boolean;
  wide?: boolean;
  children: ReactNode;
  onSubmit: () => void;
  onClose: () => void;
};

/** A modal form: content, the refusal reason if any, then 取消 and optional action. */
export function Dialog({ open, title, busy, error, submitLabel = "", danger = false, wide = false, children, onSubmit, onClose }: Props) {
  const ref = useRef<HTMLDialogElement | null>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (open && !dialog?.open) dialog?.showModal();
    if (!open && dialog?.open) dialog.close();
  }, [open]);
  // A dialog rendered only while open is removed rather than closed; closing it first hands focus back.
  useLayoutEffect(() => {
    const dialog = ref.current;
    return () => dialog?.close();
  }, []);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!busy && submitLabel) onSubmit();
  };
  return (
    <dialog ref={ref} className={`dialog${wide ? " wide" : ""}`} onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}>
      <form onSubmit={submit}>
        <h2>{title}</h2>
        <div className="dialog-body">{children}</div>
        {error ? <p className="error-text" role="alert">{error}</p> : null}
        <footer>
          <button type="button" className="button" onClick={onClose} disabled={busy}>{submitLabel ? "取消" : "关闭"}</button>
          {submitLabel ? <button type="submit" className={`button ${danger ? "danger" : "primary"}`} disabled={busy}>{busy ? "正在处理…" : submitLabel}</button> : null}
        </footer>
      </form>
    </dialog>
  );
}

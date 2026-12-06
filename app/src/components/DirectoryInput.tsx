import type { ReactNode } from "react";

type Props = {
  value: string;
  onChange: (value: string) => void;
  label: string;
  placeholder: string;
  required?: boolean;
  children?: ReactNode;
};

export function DirectoryInput({ value, onChange, label, placeholder, required, children }: Props) {
  const desktop = window.memoryDesktop;
  const browse = async () => {
    const picked = await desktop?.pickFolder(value);
    if (picked) onChange(picked);
  };

  return (
    <div className="input-row">
      <input className="input mono" value={value} onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder} required={required} aria-label={label} />
      {desktop ? <button type="button" className="button" onClick={() => void browse()}>浏览…</button> : null}
      {children}
    </div>
  );
}

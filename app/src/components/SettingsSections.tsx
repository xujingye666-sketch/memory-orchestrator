import { useCallback, useEffect, useState } from "react";
import { api, errorText } from "../api";
import { useAction } from "../useAction";
import { HOSTS, type Host, type ProbeResult, type Retrieval, type SetupInfo } from "../types";
import { Dialog } from "./Dialog";
import { ApplyProgress, applyRetrieval, draftOf, PROVIDER_LABELS, RetrievalForm, type ApplyStep, type RetrievalDraft } from "./RetrievalForm";

/** Which AI tools have memory, and putting the installation back the way this app ships it. */
export function InstallSection() {
  const [info, setInfo] = useState<SetupInfo | null>(null);
  const [choosing, setChoosing] = useState<Host[] | null>(null);
  const [note, setNote] = useState("");
  const { busy, error, setError, run } = useAction();
  const load = useCallback(() => api.setupInfo().then(setInfo, (reason) => setError(errorText(reason))), [setError]);
  useEffect(() => { void load(); }, [load]);

  const repair = (hosts?: Host[]) => run(async () => {
    const report = await api.repair(hosts);
    setChoosing(null);
    setNote([report.changed.length ? `已修复 ${report.changed.length} 处` : "安装完好，无需修复", ...report.warnings].join("；"));
    await load();
  });

  return (
    <section className="section">
      <div className="section-head">
        <h2>安装</h2>
        <div className="actions">
          {note ? <span className="muted">{note}</span> : null}
          <button type="button" className="button ghost" onClick={() => repair()} disabled={busy}>{busy && !choosing ? "正在修复…" : "修复安装"}</button>
        </div>
      </div>
      {error && !choosing ? <p className="error-text">{error}</p> : null}
      {info ? (
        <ul className="rows settings">
          <li className="row"><span>记忆库</span><span className="mono">{info.vault}</span></li>
          <li className="row">
            <span>接入记忆的工具</span>
            <span>{info.hosts.filter((host) => info.available[host]).map((host) => info.host_names[host]).join("、") || "无"}</span>
            <button type="button" className="button ghost" onClick={() => setChoosing(info.hosts)}>更改</button>
          </li>
        </ul>
      ) : null}
      {choosing && info ? (
        <Dialog open title="接入记忆的工具" busy={busy} error={error} submitLabel="保存" onClose={() => setChoosing(null)} onSubmit={() => repair(choosing)}>
          <ul className="host-list">
            {HOSTS.map((host) => (
              <li key={host}>
                <label className={info.available[host] ? "" : "muted"}>
                  <input type="checkbox" checked={choosing.includes(host)} disabled={!info.available[host]}
                    onChange={(event) => setChoosing(event.target.checked ? [...choosing, host] : choosing.filter((item) => item !== host))} />
                  <span>{info.host_names[host]}</span>
                  {info.available[host] ? null : <small>这台电脑上没找到</small>}
                </label>
              </li>
            ))}
          </ul>
          {choosing.includes("dsh") && !info.hosts.includes("dsh") ? (
            <p className="notice">接入 DeepSeek Harness 时，会将其运行 Hook 的默认沙箱设为「完全访问」，但各会话仍按各自的权限运行。</p>
          ) : null}
        </Dialog>
      ) : null}
    </section>
  );
}

function describeRetrieval(current: Retrieval, kind: "embedding" | "rerank") {
  const choice = current[kind];
  if (choice.provider === "local") {
    const name = current.local.models.find((model) => model.id === choice.model)?.name ?? choice.model;
    return `${PROVIDER_LABELS.local}：${name}`;
  }
  if (choice.provider === "api") return `${PROVIDER_LABELS.api}：${choice.model}`;
  return PROVIDER_LABELS.off;
}

/** The embedding and rerank choices, changing them, timing this machine and calibrating the pointer thresholds. */
export function RetrievalSection() {
  const [current, setCurrent] = useState<Retrieval | null>(null);
  const [draft, setDraft] = useState<RetrievalDraft | null>(null);
  const [progress, setProgress] = useState<ApplyStep | null>(null);
  const [note, setNote] = useState("");
  const { busy, error, setError, run } = useAction();
  const load = useCallback(() => api.retrieval().then(setCurrent, (reason) => setError(errorText(reason))), [setError]);
  useEffect(() => { void load(); }, [load]);

  const speed = (probe: ProbeResult) => `本地模型运行在 ${probe.name} 上：单次搜索约 ${probe.query_ms} 毫秒，重排 30 条约 ${probe.rerank_seconds} 秒`;

  const save = () => run(async () => {
    if (!current || !draft) return;
    try {
      const result = await applyRetrieval(current, draft, setProgress);
      setCurrent(result.retrieval);
      setDraft(null);
      setNote([result.probe ? speed(result.probe) : "已保存",
        result.retrieval.needs_calibration ? "这个模型还没校准过，用一段时间后再点「校准」" : ""].filter(Boolean).join("；"));
    } finally {
      setProgress(null);
    }
  });
  const reprobe = () => run(async () => {
    const probe = await api.probe();
    setNote(`${speed(probe)}${probe.rerank_ok ? "" : "，本地重排速度会偏慢"}`);
    await load();
  });
  const calibrate = () => run(async () => {
    const result = await api.calibrate();
    setCurrent(result);
    setNote(`已根据 ${result.calibrated?.prompts} 条真实提问完成校准，提醒门槛已设为 ${result.calibrated?.threshold}`);
  });

  return (
    <section className="section">
      <div className="section-head">
        <h2>检索</h2>
        <div className="actions">
          {current?.embedding.provider === "local" ? <button type="button" className="button ghost" onClick={reprobe} disabled={busy}>重新测速</button> : null}
          {current && current.embedding.provider !== "off" ? <button type="button" className="button ghost" onClick={calibrate} disabled={busy}>校准</button> : null}
          <button type="button" className="button ghost" onClick={() => current && setDraft(draftOf(current))} disabled={busy || !current}>更改</button>
        </div>
      </div>
      {note && !draft ? <p className="muted">{note}</p> : null}
      {busy && !draft ? <p className="muted">正在处理，可能需要一两分钟…</p> : null}
      {error && !draft ? <p className="error-text">{error}</p> : null}
      {current ? (
        <ul className="rows settings">
          <li className="row"><span>语义向量</span><span>{describeRetrieval(current, "embedding")}</span></li>
          <li className="row"><span>重排</span><span>{describeRetrieval(current, "rerank")}</span></li>
        </ul>
      ) : null}
      {draft && current ? (
        <Dialog open wide title="检索设置" busy={busy} error={error} submitLabel="保存" onClose={() => setDraft(null)} onSubmit={save}>
          <RetrievalForm current={current} draft={draft} onChange={setDraft} disabled={busy} />
          <ApplyProgress step={progress} />
        </Dialog>
      ) : null}
    </section>
  );
}

import { useCallback, useEffect, useState } from "react";
import { ArrowClockwise, CheckCircle, Plus, WarningCircle } from "@phosphor-icons/react";
import { api, errorText } from "../api";
import { useAction } from "../useAction";
import { useSessionSync } from "../useSessionSync";
import type { ArchiveIntegrity, Doctor, SyncRun, SystemStatus } from "../types";
import { Dialog } from "./Dialog";
import { DirectoryInput } from "./DirectoryInput";
import { InstallSection, RetrievalSection } from "./SettingsSections";

export function SystemPage({ onSynced }: { onSynced?: () => Promise<void> }) {
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [error, setError] = useState("");
  const [doctor, setDoctor] = useState<Doctor | null>(null);
  const [checkingUp, setCheckingUp] = useState(false);
  const [integrity, setIntegrity] = useState<ArchiveIntegrity | null>(null);
  const { busy: checking, error: integrityError, run: runIntegrity } = useAction();

  const load = useCallback(() => api.system().then((next) => { setStatus(next); setError(""); }, (reason) => setError(errorText(reason))), []);
  useEffect(() => { void load(); }, [load]);

  const refresh = () => Promise.all([load(), onSynced?.()]);
  const { note: syncNote, busy: syncing, error: syncError, sync } = useSessionSync(refresh);
  const checkIntegrity = () => runIntegrity(async () => {
    setIntegrity(null);
    setIntegrity(await api.archiveIntegrity());
  });

  const runDoctor = async () => {
    setCheckingUp(true);
    try {
      setDoctor(await api.doctor());
    } catch (reason) {
      setDoctor({ ok: false, problems: [errorText(reason)] });
    } finally {
      setCheckingUp(false);
    }
  };

  const lastRun = status?.latest;
  // `latest` only moves on a round that finished, so a newer crash in the journal is the latest news.
  const newest = status?.runs[0];
  // A run that crashed after recording `latest` has the same time, to the second.
  const fresher = newest && (!lastRun || Date.parse(newest.time) >= Date.parse(lastRun.time));
  const crash = fresher && newest.status === "crashed" ? newest : null;
  const backupFailed = fresher && newest.status !== "crashed" && newest.backup === "failed";

  return (
    <div className="page">
      <header className="page-header">
        <div className="page-title">
          <h1>系统</h1>
          <button type="button" className="button primary" onClick={runDoctor} disabled={checkingUp}>{checkingUp ? "正在体检…" : "体检"}</button>
        </div>
      </header>
      <div className="page-body">
        {error ? <p className="error-text">{error}</p> : null}
        {doctor ? (
          <section className="section">
            <h2>体检</h2>
            <Verdict ok={doctor.ok} text={doctor.ok ? "一切正常：安装完整，记忆库干净，最近的存档、Hook 和提醒都在正常工作" : "发现以下问题"} />
            {doctor.problems.length ? <pre className="output">{doctor.problems.join("\n")}</pre> : null}
          </section>
        ) : null}
        <InstallSection />
        <RetrievalSection />
        {status ? (
          <>
            <ExcludedSection directories={status.excluded ?? []} onChanged={refresh} />
            <section className="section">
              <h2>记忆库格式</h2>
              <Verdict ok={status.check.ok} text={status.check.ok ? "所有现状、待办和项目表都符合规则" : "有文件不符合规则，请按以下位置修改"} />
              {status.check.ok ? null : <pre className="output">{status.check.output}</pre>}
            </section>
            <section className="section">
              <div className="section-head">
                <h2>存档完整性</h2>
                <button type="button" className="button ghost" onClick={checkIntegrity} disabled={checking}>
                  {checking ? "正在检查…" : "检查存档"}
                </button>
              </div>
              {integrityError ? <p className="error-text">{integrityError}</p> : null}
              {integrity ? <>
                <Verdict ok={!integrity.issues.length} text={integrity.issues.length
                  ? `已检查 ${integrity.files} 份存档与 ${integrity.indexed} 条索引，发现 ${integrity.issues.length} 个问题`
                  : `已检查 ${integrity.files} 份存档，文件与索引一致`} />
                {integrity.issues.length ? <ul className="rows">
                  {integrity.issues.map((issue) => <li className="row" key={`${issue.session}:${issue.kind}`}>
                    <span className="mono">{issue.session}</span><span>{issue.detail}</span>
                  </li>)}
                </ul> : null}
              </> : null}
            </section>
            <section className="section">
              <div className="section-head">
                <h2>后台存档</h2>
                <div className="actions">
                  {syncNote ? <span className="muted">{syncNote}</span> : null}
                  <button type="button" className="button ghost" onClick={sync} disabled={syncing}>
                    <ArrowClockwise size={16} />{syncing ? "正在同步…" : "立即同步"}
                  </button>
                </div>
              </div>
              {syncError ? <p className="error-text">{syncError}</p> : null}
              {crash ? (
                <Verdict ok={false} text="最近一次运行因出错而中断" />
              ) : backupFailed ? (
                <Verdict ok={false} text="最近一次备份没成功，下一轮会重试" />
              ) : lastRun ? (
                <Verdict ok={!lastRun.archive_errors.length} text={lastRun.archive_errors.length
                  ? `最近一次有 ${lastRun.archive_errors.length} 个会话存档失败，下一轮会重试`
                  : "最近一次运行正常"} />
              ) : status.runs.length ? null : <p className="empty">目前还没有运行记录。计划任务 AgentMemorySync 会每 15 分钟把会话存入原始存档。</p>}
              {(crash ? [crash.error] : lastRun?.archive_errors ?? []).map((reason, index) => <pre className="output" key={index}>{reason}</pre>)}
              {status.runs.length ? (
                <table className="table">
                  <thead><tr><th>时间</th><th className="number">新存档</th><th>结果</th></tr></thead>
                  <tbody>
                    {status.runs.map((run, index) => (
                      <tr key={index}>
                        <td className="mono">{run.time ? new Date(run.time).toLocaleString("zh-CN", { hour12: false }) : "—"}</td>
                        <td className="number">{run.status === "crashed" ? "—" : run.archived}</td>
                        <td><RunResult run={run} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : null}
            </section>
          </>
        ) : !error ? <p className="muted">正在检查…</p> : null}
      </div>
    </div>
  );
}

function ExcludedSection({ directories, onChanged }: { directories: string[]; onChanged: () => Promise<unknown> }) {
  const [adding, setAdding] = useState(false);
  const [directory, setDirectory] = useState("");
  const [removing, setRemoving] = useState<string | null>(null);
  const { busy, error, setError, run } = useAction();

  const openAdd = () => {
    setError("");
    setDirectory("");
    setAdding(true);
  };

  const add = () => run(async () => {
    try {
      await api.excludeDirectory(directory);
      setAdding(false);
    } finally {
      await onChanged();
    }
  });

  const restore = () => run(async () => {
    if (!removing) return;
    await api.includeDirectory(removing);
    setRemoving(null);
    await onChanged();
  });

  return (
    <section className="section">
      <div className="section-head">
        <h2>排除目录</h2>
        <button type="button" className="button ghost" onClick={openAdd}><Plus size={16} />添加目录</button>
      </div>
      {directories.length ? (
        <ul className="rows excluded-list">
          {directories.map((item) => (
            <li className="row" key={item}>
              <span className="mono row-main" title={item}>{item}</span>
              <button type="button" className="button ghost" onClick={() => { setError(""); setRemoving(item); }}>恢复记忆</button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">还没有排除的目录。加入这里的目录及其子目录下的会话不会注入记忆、提醒或存档。</p>
      )}
      <Dialog open={adding} wide title="添加排除目录" busy={busy} error={error} submitLabel="加入排除" danger
        onSubmit={add} onClose={() => setAdding(false)}>
        <div className="field">
          <span>目录路径</span>
          <DirectoryInput value={directory} onChange={setDirectory} placeholder="D:\临时测试目录" required label="要排除的目录路径" />
          <small>该目录及其子目录下的会话都会被屏蔽，不注入、不提醒、不存档</small>
        </div>
        <p className="notice warning">加入排除后，该目录下已存档的会话会移入回收站。如果该目录已登记为项目，请先移除项目。</p>
      </Dialog>
      <Dialog open={removing !== null} title="恢复这个目录的记忆？" busy={busy} error={error} submitLabel="恢复记忆"
        onSubmit={restore} onClose={() => setRemoving(null)}>
        <p className="mono">{removing}</p>
        <p className="muted">移除后，该目录及其子目录下之后的新会话（以及继续活跃的旧会话）会重新进入记忆；之前移入回收站的存档不会自动恢复。</p>
      </Dialog>
    </section>
  );
}

function RunResult({ run }: { run: SyncRun }) {
  if (run.status === "crashed") return <span className="danger-text" title={run.error}>出错中断</span>;
  const failures = [
    run.archive_errors.length ? `${run.archive_errors.length} 个失败` : "",
    run.backup === "failed" ? "备份失败" : ""
  ].filter(Boolean).join("，");
  return failures ? <span className="danger-text">{failures}</span> : <>正常</>;
}

function Verdict({ ok, text }: { ok: boolean; text: string }) {
  return (
    <p className={`verdict ${ok ? "ok" : "bad"}`}>
      {ok ? <CheckCircle size={16} weight="fill" aria-hidden="true" /> : <WarningCircle size={16} weight="fill" aria-hidden="true" />}
      {text}
    </p>
  );
}

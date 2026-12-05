import { useEffect, useState } from "react";
import { CheckCircle, FolderOpen, WarningCircle } from "@phosphor-icons/react";
import { api, errorText } from "../api";
import { useAction } from "../useAction";
import { HOSTS, type Host, type Retrieval, type SetupInfo, type SetupReport } from "../types";
import { BrandMark } from "./BrandMark";
import { Dialog } from "./Dialog";
import { ApplyProgress, applyRetrieval, draftOf, RetrievalForm, type ApplyResult, type ApplyStep, type RetrievalDraft } from "./RetrievalForm";

const EXPERIMENTAL: Host[] = ["antigravity", "dsh"];
const STEPS = [
  { id: "start", label: "准备" }, { id: "vault", label: "记忆库" }, { id: "hosts", label: "AI 工具" }, { id: "retrieval", label: "语义检索" }, { id: "done", label: "完成" }
] as const;
type Step = (typeof STEPS)[number]["id"];

/** First run: Git, where the Vault goes, which AI tools get memory, how search finds meaning; then the app opens. */
export function SetupWizard({ info: initial, onDone }: { info: SetupInfo; onDone: () => void }) {
  const [info, setInfo] = useState(initial);
  const [step, setStep] = useState<Step>("start");
  const [vault, setVault] = useState(initial.vault || initial.suggested_vault);
  const [hosts, setHosts] = useState<Host[]>(() => HOSTS.filter((host) => initial.available[host] && host !== "dsh"));
  const [askDsh, setAskDsh] = useState(false);
  const [report, setReport] = useState<SetupReport | null>(null);
  const [retrieval, setRetrieval] = useState<Retrieval | null>(null);
  const [draft, setDraft] = useState<RetrievalDraft | null>(null);
  const [progress, setProgress] = useState<ApplyStep | null>(null);
  const [applied, setApplied] = useState<ApplyResult | null>(null);
  const { busy, error, setError, run } = useAction();

  useEffect(() => {
    if (step !== "retrieval" || retrieval) return;
    api.retrieval().then((current) => { setRetrieval(current); setDraft(draftOf(current, true)); }, (reason) => setError(errorText(reason)));
  }, [step, retrieval, setError]);

  const installGit = () => run(async () => {
    await api.installGit();
    setInfo(await api.setupInfo());
  });
  const install = () => run(async () => {
    setReport(await api.install(vault, hosts));
    setStep("retrieval");
  });
  const saveRetrieval = () => run(async () => {
    if (!retrieval || !draft) return;
    try {
      setApplied(await applyRetrieval(retrieval, draft, setProgress, true));
      setStep("done");
    } finally {
      setProgress(null);
    }
  });
  const toggle = (host: Host, on: boolean) => {
    if (host === "dsh" && on) {
      setAskDsh(true);
      return;
    }
    setHosts((current) => on ? [...current, host] : current.filter((item) => item !== host));
  };
  const pick = async () => {
    const chosen = await window.memoryDesktop?.pickFolder(vault);
    if (chosen) setVault(chosen);
  };
  const index = STEPS.findIndex((item) => item.id === step);

  return (
    <div className="wizard">
      <div className="wizard-column">
        <div className="brand"><BrandMark /><span>记忆统筹</span></div>
        <ol className="wizard-steps" aria-label="设置步骤">
          {STEPS.map((item, position) => (
            <li key={item.id} className={position === index ? "active" : position < index ? "done" : ""} aria-current={position === index ? "step" : undefined}>
              {item.label}
            </li>
          ))}
        </ol>

        {step === "start" ? (
          <section className="wizard-page">
            <h1>让 AI 工具记住你的项目</h1>
            <p>记忆统筹为 Claude Code、Codex 等 AI 编程工具提供共用的记忆库：记录每个项目在做什么、接下来该做什么，以及能随时搜索的历史会话。设置只需几步，数据都存在这台电脑上。</p>
            {info.git ? (
              <p className="verdict ok"><CheckCircle size={16} weight="fill" aria-hidden="true" />已找到 Git，记忆库的每次修改都能找回</p>
            ) : (
              <>
                <p className="verdict bad"><WarningCircle size={16} weight="fill" aria-hidden="true" />这台电脑还没装 Git。记忆库靠它保存每次修改的历史</p>
                <button type="button" className="button" onClick={installGit} disabled={busy}>{busy ? "正在安装 Git…" : "自动安装 Git"}</button>
              </>
            )}
            {error ? <p className="error-text">{error}</p> : null}
            <footer className="wizard-actions">
              <button type="button" className="button primary" disabled={!info.git || busy} onClick={() => setStep("vault")}>下一步</button>
            </footer>
          </section>
        ) : null}

        {step === "vault" ? (
          <section className="wizard-page">
            <h1>记忆库放在哪</h1>
            <p>记忆库是一个普通文件夹，里面是可以直接打开的 Markdown 文件。选一个空文件夹会新建记忆库；选已有的记忆库会直接使用。</p>
            <label className="field">
              <span>文件夹</span>
              <div className="input-row">
                <input className="input mono" value={vault} onChange={(event) => setVault(event.target.value)} required />
                {window.memoryDesktop ? <button type="button" className="button" onClick={pick}><FolderOpen size={16} />浏览</button> : null}
              </div>
            </label>
            <footer className="wizard-actions">
              <button type="button" className="button" onClick={() => setStep("start")}>上一步</button>
              <button type="button" className="button primary" disabled={!vault.trim()} onClick={() => setStep("hosts")}>下一步</button>
            </footer>
          </section>
        ) : null}

        {step === "hosts" ? (
          <section className="wizard-page">
            <h1>给哪些 AI 工具接上记忆</h1>
            <p>接上之后，这些工具每次开新会话都会先读一遍项目现状，做完一步就自动更新；后台每 15 分钟把会话存进档案，方便日后搜索。</p>
            <ul className="host-list">
              {HOSTS.map((host) => (
                <li key={host}>
                  <label className={info.available[host] ? "" : "muted"}>
                    <input type="checkbox" checked={hosts.includes(host)} disabled={!info.available[host] || busy}
                      onChange={(event) => toggle(host, event.target.checked)} />
                    <span>{info.host_names[host]}</span>
                    {EXPERIMENTAL.includes(host) ? <span className="tag">实验性</span> : null}
                    {info.available[host] ? null : <small>这台电脑上没找到</small>}
                  </label>
                </li>
              ))}
            </ul>
            <p className="muted">标有「实验性」的工具，记忆功能依赖当前版本的内部细节，升级后可能暂时失效。之后可以在系统页修复安装。</p>
            {error ? <p className="error-text">{error}</p> : null}
            <footer className="wizard-actions">
              <button type="button" className="button" onClick={() => setStep("vault")} disabled={busy}>上一步</button>
              <button type="button" className="button primary" onClick={install} disabled={busy}>{busy ? "正在安装…" : "安装"}</button>
            </footer>
          </section>
        ) : null}

        {step === "retrieval" ? (
          <section className="wizard-page">
            <h1>语义检索</h1>
            <p>开启后，搜索能按意思找到内容，聊到以前做过的事时还会自动提醒。推荐用本地模型：免费、不用注册，数据不出这台电脑，首次使用需要下载约 1.3 GB 的模型。</p>
            {report?.warnings.map((warning) => <p className="notice" key={warning}>{warning}</p>)}
            {retrieval && draft ? <RetrievalForm current={retrieval} draft={draft} onChange={setDraft} disabled={busy} /> : !error ? <p className="muted">正在读取…</p> : null}
            <ApplyProgress step={progress} />
            {error ? <p className="error-text">{error}</p> : null}
            <footer className="wizard-actions">
              <button type="button" className="button" disabled={busy} onClick={() => setStep("done")}>先跳过</button>
              <button type="button" className="button primary" disabled={busy || !draft} onClick={saveRetrieval}>{busy ? "正在准备…" : "保存"}</button>
            </footer>
          </section>
        ) : null}

        {step === "done" ? (
          <section className="wizard-page">
            <h1>都准备好了</h1>
            <p>记忆库位于 <code>{report?.vault}</code>。已接入的工具从下一个新会话开始使用记忆。</p>
            {applied?.probe ? (
              <p className="muted">本地模型跑在 {applied.probe.name} 上，搜索一次约 {applied.probe.query_ms} 毫秒。</p>
            ) : null}
            {applied?.rerankSkipped ? (
              <p className="notice">这台电脑重排一次搜索结果要 {applied.probe?.rerank_seconds} 秒左右，太慢了，所以先不开本地重排。想开的话，可以在系统页改用云端重排。</p>
            ) : null}
            {report?.warnings.map((warning) => <p className="notice" key={warning}>{warning}</p>)}
            <footer className="wizard-actions">
              <button type="button" className="button primary" onClick={onDone}>开始使用</button>
            </footer>
          </section>
        ) : null}
      </div>
      {askDsh ? (
        <Dialog open title="接入 DeepSeek Harness" busy={false} error="" submitLabel="仍然接入" onClose={() => setAskDsh(false)}
          onSubmit={() => { setHosts((current) => [...current, "dsh"]); setAskDsh(false); }}>
          <p>DeepSeek Harness 运行 Hook 时拿不到会话自己的权限，只能用默认权限。为了让记忆 Hook 能读写文件，接入时会把它的默认沙箱设为「完全访问」。各个会话仍按自己设置的权限运行。</p>
          <p>接入时会为它安装一个桥接插件。DeepSeek Harness 升级后，需要回到这里修复安装，再重启它。</p>
        </Dialog>
      ) : null}
    </div>
  );
}

import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorText } from "./api";
import { Sidebar } from "./components/Sidebar";
import { OverviewPage } from "./components/OverviewPage";
import { ProjectPage } from "./components/ProjectPage";
import { InsightsPage } from "./components/InsightsPage";
import { SearchPage } from "./components/SearchPage";
import { SystemPage } from "./components/SystemPage";
import { ProjectDialog } from "./components/ProjectDialog";
import { SetupWizard } from "./components/SetupWizard";
import { UpdateBanner } from "./components/UpdateBanner";
import type { Overview, SetupInfo, View } from "./types";

/** The wizard until this machine has the memory system, then the app. */
export default function App() {
  const [setup, setSetup] = useState<SetupInfo | null>(null);
  const [setupError, setSetupError] = useState("");
  const check = useCallback(() => api.setupInfo().then((info) => { setSetup(info); setSetupError(""); }, (reason) => setSetupError(errorText(reason))), []);
  useEffect(() => { void check(); }, [check]);
  if (setupError) {
    return (
      <div className="page-message">
        <h1>记忆统筹没能启动</h1>
        <p className="error-text">{setupError}</p>
        <button type="button" className="button" onClick={check}>重试</button>
      </div>
    );
  }
  if (!setup) return <p className="page-message muted">正在启动…</p>;
  if (!setup.installed) return <SetupWizard info={setup} onDone={check} />;
  return <><UpdateBanner /><RepairNotice error={setup.repair_error ?? ""} /><Memory /></>;
}

/** The repair an update runs by itself failed: the hooks may still run the old Runtime. */
function RepairNotice({ error }: { error: string }) {
  const [shown, setShown] = useState(Boolean(error));
  if (!shown) return null;
  return (
    <div className="update-banner" role="alert">
      <span>升级后自动修复安装没有成功，到「系统」页点「修复安装」重试：{error}</span>
      <button type="button" className="button ghost" onClick={() => setShown(false)}>知道了</button>
    </div>
  );
}

function Memory() {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [loadError, setLoadError] = useState("");
  const [view, setView] = useState<View>({ page: "overview" });
  const shown = useRef(view);
  const [creating, setCreating] = useState(false);
  // An editor with unsaved text registers here, so leaving the page asks first.
  const dirty = useRef(false);
  const setDirty = useCallback((value: boolean) => { dirty.current = value; }, []);

  // Each overview costs a memoryctl run. One asked for while another runs may follow a change that run
  // began before, so it waits for that run and reads again; every ask made meanwhile shares that second read.
  const pending = useRef<Promise<void> | null>(null);
  const queued = useRef<Promise<void> | null>(null);
  const reload = useCallback((): Promise<void> => {
    if (pending.current) {
      queued.current ??= pending.current.then(() => { queued.current = null; return reload(); });
      return queued.current;
    }
    pending.current = api.overview()
      .then((next) => { setOverview(next); setLoadError(""); }, (reason) => setLoadError(errorText(reason)))
      .finally(() => { pending.current = null; });
    return pending.current;
  }, []);

  useEffect(() => {
    void reload();
    const onFocus = () => { if (!dirty.current) void reload(); };
    const onUnload = (event: BeforeUnloadEvent) => { if (dirty.current) event.preventDefault(); };
    window.addEventListener("focus", onFocus);
    window.addEventListener("beforeunload", onUnload);
    return () => {
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("beforeunload", onUnload);
    };
  }, [reload]);

  const navigate = useCallback((next: View) => {
    // Going to the page already open leaves nothing; its editor stays, and so must the guard over it.
    if (dirty.current && JSON.stringify(next) === JSON.stringify(shown.current)) return;
    if (dirty.current && !window.confirm("修改还没保存，离开后会丢失。确定离开？")) return;
    dirty.current = false;
    shown.current = next;
    setView(next);
  }, []);

  const project = view.page === "project" ? overview?.projects.find((item) => item.id === view.id) : undefined;

  return (
    <div className="shell">
      <Sidebar overview={overview} view={view} onNavigate={navigate} onCreate={() => setCreating(true)} onRefresh={reload} />
      <main className="main">
        {loadError ? (
          <div className="page-message">
            <h1>无法读取记忆库</h1>
            <p className="error-text">{loadError}</p>
            <button type="button" className="button" onClick={reload}>重试</button>
          </div>
        ) : !overview ? (
          <p className="page-message muted">正在读取记忆库…</p>
        ) : view.page === "overview" ? (
          <OverviewPage overview={overview} onNavigate={navigate} />
        ) : view.page === "project" ? (
          project ? (
            <ProjectPage key={project.id} project={project} projects={overview.projects} view={view} maxBytes={overview.state_max_bytes}
              onNavigate={navigate} onChanged={reload} onDirty={setDirty} />
          ) : (
            <div className="page-message"><h1>这个项目已不存在</h1><p className="muted">项目表里没有 {view.id}，可能刚被移除。</p></div>
          )
        ) : view.page === "search" ? (
          <SearchPage search={view} projects={overview.projects} onNavigate={navigate} />
        ) : view.page === "insights" ? (
          <InsightsPage projects={overview.projects} />
        ) : (
          <SystemPage onSynced={reload} />
        )}
      </main>
      {creating ? <ProjectDialog onClose={() => setCreating(false)} onSaved={async (id) => {
        setCreating(false);
        await reload();
        navigate({ page: "project", id, tab: "state" });
      }} /> : null}
    </div>
  );
}

import type {
  ArchiveIntegrity, Doctor, DownloadJob, Host, Insights, MemoryFile, Overview, ProbeResult, Project, Retrieval, RollbackPlan, RollbackResult, SearchFilters,
  SearchResponse, SessionDetail, SetupInfo, SetupReport, SyncResult, SystemStatus
} from "./types";

// A browser launched from the development console receives its credential in the URL fragment.
const access = new URLSearchParams(window.location.hash.slice(1)).get("access");
if (access) {
  window.sessionStorage.setItem("memory-access", access);
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
}

async function request<T>(method: string, endpoint: string, body?: unknown): Promise<T> {
  const headers = new Headers();
  const token = window.sessionStorage.getItem("memory-access");
  if (token) headers.set("x-memory-access", token);
  if (body !== undefined) headers.set("content-type", "application/json");
  const response = await fetch(endpoint, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  const payload = await response.json() as T & { error?: string };
  if (!response.ok) throw new Error(payload.error || `请求失败：HTTP ${response.status}`);
  return payload;
}

export const errorText = (reason: unknown) => reason instanceof Error ? reason.message : String(reason);
export const minute = (time: string) => time.replace("T", " ").slice(0, 16);

export function formatSync(result: SyncResult): string {
  if (result.status === "busy") return "后台正在同步，请稍后再试";
  if (result.archive_errors.length) return `已同步 ${result.archived} 个会话，${result.archive_errors.length} 个失败`;
  return result.archived ? `已同步 ${result.archived} 个会话` : "已是最新";
}

type Done = { message: string };
export type ProjectFields = Pick<Project, "name" | "id" | "directories" | "summary">;

export const api = {
  overview: () => request<Overview>("GET", "/api/overview"),
  file: (path: string) => request<MemoryFile>("GET", `/api/file?${new URLSearchParams({ path })}`),
  save: (file: MemoryFile, text: string) => request<Done>("PUT", "/api/files", { files: [{ path: file.path, revision: file.revision, text }] }),
  createProject: (fields: ProjectFields) => request<Done>("POST", "/api/projects", fields),
  updateProject: (fields: ProjectFields) => request<Done>("PUT", "/api/projects", fields),
  removeProject: (id: string) => request<Done>("DELETE", "/api/projects", { id }),
  excludeDirectory: (directory: string) => request<Done>("POST", "/api/excluded", { directory }),
  includeDirectory: (directory: string) => request<Done>("DELETE", "/api/excluded", { directory }),
  session: (session: string) => request<SessionDetail>("GET", `/api/session?${new URLSearchParams({ session })}`),
  deleteSession: (session: string) => request<Done>("DELETE", "/api/sessions", { session }),
  moveSession: (session: string, project: string) => request<Done>("POST", "/api/sessions/move", { session, project }),
  sync: () => request<SyncResult>("POST", "/api/sync"),
  rollbackPreview: (project: string) => request<RollbackPlan>("GET", `/api/rollback?${new URLSearchParams({ project })}`),
  rollback: (id: string, token: string) => request<RollbackResult>("POST", "/api/rollback", { id, token }),
  search: (query: string, filters: SearchFilters = {}) => {
    const params = new URLSearchParams({ q: query });
    for (const [key, value] of Object.entries(filters)) {
      if (value) params.set(key, String(value));
    }
    return request<SearchResponse>("GET", `/api/search?${params}`);
  },
  insights: (days: number, project: string) => request<Insights>("GET", `/api/insights?${new URLSearchParams({ days: String(days), project })}`),
  system: () => request<SystemStatus>("GET", "/api/system"),
  archiveIntegrity: () => request<ArchiveIntegrity>("GET", "/api/archive-integrity"),
  doctor: () => request<Doctor>("POST", "/api/doctor"),
  setupInfo: () => request<SetupInfo>("GET", "/api/setup"),
  install: (vault: string, hosts: Host[]) => request<SetupReport>("POST", "/api/setup", { vault, hosts }),
  repair: (hosts?: Host[]) => request<SetupReport>("POST", "/api/repair", { hosts }),
  installGit: () => request<Done>("POST", "/api/git"),
  retrieval: () => request<Retrieval>("GET", "/api/retrieval"),
  setRetrieval: (choice: object) => request<Retrieval>("PUT", "/api/retrieval", choice),
  calibrate: () => request<Retrieval>("POST", "/api/retrieval/calibrate"),
  probe: () => request<ProbeResult>("POST", "/api/models/probe"),
  download: (id: string) => request<DownloadJob>("POST", "/api/models/download", { id }),
  downloadStatus: () => request<DownloadJob>("GET", "/api/models/download")
};

/** Download a local model, reporting progress, until it is in place; rejects with the reason it failed. */
export async function downloadModel(id: string, progress: (job: DownloadJob) => void): Promise<void> {
  let job = await api.download(id);
  while (job.state === "running") {
    progress(job);
    await new Promise((resolve) => setTimeout(resolve, 700));
    job = await api.downloadStatus();
  }
  progress(job);
  if (job.state !== "done") throw new Error(job.error || "下载没有完成");
}

export const megabytes = (bytes = 0) => `${Math.round(bytes / 1024 / 1024)} MB`;

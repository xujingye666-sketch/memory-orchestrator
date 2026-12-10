// Shapes of the local API; overview mirrors `memoryctl overview`.

export type TodoKind = "" | "起始日" | "话题";

export type Todo = { line: string; kind: TodoKind; value: string; text: string; due: boolean };

/** Who started a session when the user did not: a sub-agent, a task another host was handed, a side thread. */
export type SessionRole = "" | "subagent" | "delegate" | "side";

export type ArchivedSession = {
  session: string;
  host: string;
  title: string;
  started: string;
  last_active: string;
  turns: number;
  /** The session it is nested under, "" for one of the user's own or a delegated task nobody claimed. */
  parent: string;
  role: SessionRole;
  models: string[];
  skills: string[];
  /** How many files it changed. */
  files: number;
};

export type SessionEntry = { kind: "用户" | "助手" | "命令" | "报错" | "技能" | "文件" | "子会话"; text: string; at: string };

/** What `memoryctl show-session` adds to the entries: the session's place and what it used and changed. */
export type SessionDetail = {
  session: string;
  entries: SessionEntry[];
  parent?: string;
  role?: SessionRole;
  children?: { session: string; role: SessionRole; title: string }[];
  models?: Record<string, number>;
  tools?: Record<string, number>;
  tokens?: Tokens;
  skills?: Record<string, number>;
  files?: string[];
  commands?: number;
  errors?: number;
};

export type Tokens = { input?: number; cached?: number; output?: number };

export type Ranked = { name: string; count: number; sessions: number };

/** `memoryctl insights`: what the sessions of a period used, and how memory served them. */
export type Insights = {
  sessions: Partial<Record<"own" | Exclude<SessionRole, "">, number>>;
  skills: Ranked[];
  tools: Ranked[];
  mcp: Ranked[];
  models: Ranked[];
  tokens: Record<string, Tokens>;
  health: { sessions: number; wrote: number; retrieved: number; pointers: number; expanded: number; nudges: number; answered: number };
};

export type SyncResult = { status: "ok" | "busy"; archived: number; archive_errors: string[]; vectors?: string };

export type RollbackFile = { path: string; before: string | null; after: string | null };

export type RollbackSession = {
  session: string;
  host: string;
  short_id: string;
  archived: boolean;
  title: string;
  started: string;
  last_active: string;
  turns: number;
};

export type RollbackPlan = {
  project_id: string;
  project_name: string;
  can_rollback: boolean;
  reason: string;
  token: string;
  actor: string;
  short_id: string;
  committed_at: string;
  files: RollbackFile[];
  session: RollbackSession | null;
};

export type RollbackResult = { commit: string; files: string[]; forgotten_session: string };

export type Project = {
  id: string;
  name: string;
  dir: string;
  directories: string[];
  summary: string;
  state_bytes: number | null;
  todos: Todo[];
  todo_errors: string[];
  archived: ArchivedSession[];
};

export type Overview = { today: string; state_max_bytes: number; projects: Project[] };

export type MemoryFile = { path: string; text: string | null; revision: string | null };

export type SearchResult = { kind: "现状" | "待办"; title: string; path: string; project_id: string; excerpt: string };

export type ArchiveChunk = { project_id: string; day: string; session: string; turn: number; text: string; header: string };

export type SearchFilters = { host?: string; skill?: string; file?: string; model?: string; nested?: boolean };

/** `dates` is the inclusive range a time expression in the query narrowed the sessions to. */
export type SearchResponse = { semantic: boolean; reranked: boolean; dates: [string, string] | null; results: SearchResult[]; chunks: ArchiveChunk[] };

export type ArchiveRun = { time: string; archived: number; archive_errors: string[] };

/** A line of logs/sync.jsonl: a round that changed something, or one that stopped on an error. */
export type SyncRun =
  | (ArchiveRun & { status?: "ok"; backup?: "ok" | "failed" })
  | { time: string; status: "crashed"; error: string };

export type SystemStatus = {
  check: { ok: boolean; output: string };
  excluded: string[];
  latest: ArchiveRun | null;
  runs: SyncRun[];
};

export type ArchiveIntegrity = {
  files: number;
  indexed: number;
  issues: { session: string; kind: "missing" | "unreadable" | "unindexed"; detail: string }[];
};

export type ProjectTab = "state" | "todo" | "sessions";

export type View =
  | { page: "overview" }
  | { page: "project"; id: string; tab: ProjectTab; session?: string }
  | { page: "search"; query: string; filters?: SearchFilters }
  | { page: "insights" }
  | { page: "system" };

export const UNASSIGNED = "unassigned";

export const HOSTS = ["claude", "codex", "antigravity", "dsh"] as const;
export type Host = (typeof HOSTS)[number];

export type SetupInfo = {
  /** Why repairing after an update failed; empty when it did not run or worked. */
  repair_error?: string;
  home: string;
  installed: boolean;
  vault: string;
  hosts: Host[];
  suggested_vault: string;
  available: Record<Host, boolean>;
  host_names: Record<Host, string>;
  git: boolean;
  app_version: string;
};

export type SetupReport = { home: string; vault: string; hosts: Host[]; available: Record<Host, boolean>; changed: string[]; warnings: string[] };

export type Provider = "local" | "api" | "off";

export type RetrievalChoice = { provider: Provider; model: string; url: string; has_key: boolean; dimensions: number; query_prefix: string };

export type LocalModel = { id: string; kind: "embedding" | "rerank"; name: string; size: number; license: string; installed: boolean };

export type Preset = {
  id: string;
  name: string;
  embedding?: { url: string; model: string; dimensions: number; query_prefix?: string };
  rerank?: { url: string; model: string };
};

export type Retrieval = {
  embedding: RetrievalChoice;
  rerank: RetrievalChoice;
  local: { device: string; running: boolean; defaults: { embedding: string; rerank: string }; rerank_seconds_limit: number; models: LocalModel[] };
  presets: Preset[];
  pointers: { threshold: number; topic_similarity: number };
  needs_calibration?: boolean;
  calibrated?: { threshold: number; topic_similarity?: number; prompts: number };
};

export type ProbeResult = {
  device: string;
  name: string;
  query_ms: number;
  rerank_seconds: number;
  rerank_ok: boolean;
  tried: { device: string; name: string; query_ms: number; rerank_seconds: number; vectors_ok: boolean }[];
  failed: { device: string; name: string; error: string }[];
};

export type DownloadJob = { id?: string; state: "idle" | "running" | "done" | "failed"; done?: number; total?: number; error?: string };

export type Doctor = { ok: boolean; problems: string[] };

export type DesktopUpdate = { version: string; state: "available" | "downloading" | "ready"; percent?: number };

/** What the desktop shell gives the page (desktop/preload.cjs); absent in a browser. */
export type DesktopBridge = {
  pickFolder: (start: string) => Promise<string | null>;
  onUpdate: (listener: (update: DesktopUpdate) => void) => void;
  installUpdate: () => void;
};

declare global {
  interface Window { memoryDesktop?: DesktopBridge }
}

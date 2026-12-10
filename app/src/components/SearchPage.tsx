import { useEffect, useState } from "react";
import { api, errorText } from "../api";
import { HOSTS, UNASSIGNED, type Project, type SearchFilters, type SearchResponse, type View } from "../types";
import { hostName } from "../format";

type Props = { search: Extract<View, { page: "search" }>; projects: Project[]; onNavigate: (view: View) => void };

export function SearchPage({ search, projects, onNavigate }: Props) {
  const { query } = search;
  const filters = search.filters ?? {};
  const [outcome, setOutcome] = useState<SearchResponse | string | null>(null);
  const failed = typeof outcome === "string";
  const found = failed ? null : outcome;
  const error = failed ? outcome : "";
  // Keyed on the view object, so submitting the same words again searches again.
  useEffect(() => {
    let current = true;
    setOutcome(null);
    api.search(search.query, search.filters).then(
      (next) => { if (current) setOutcome(next); },
      (reason) => { if (current) setOutcome(errorText(reason)); }
    );
    return () => { current = false; };
  }, [search]);
  const nameOf = (id: string) => projects.find((project) => project.id === (id || UNASSIGNED))?.name ?? id;
  const narrow = (change: SearchFilters) => onNavigate({ page: "search", query, filters: { ...filters, ...change } });
  const narrowed = Object.values(filters).some(Boolean);
  const dates = found?.dates;
  const span = dates ? (dates[0] === dates[1] ? dates[0] : `${dates[0]} 至 ${dates[1]}`) : "";

  return (
    <div className="page">
      <header className="page-header">
        <h1>搜索「{query}」</h1>
        <Filters filters={filters} onChange={narrow} />
        {error ? null : <p className="muted">{found ? `${found.chunks.length + found.results.length} 条结果${span ? `，会话只看 ${span}` : ""}${found.semantic ? "" : "，当前只按关键词排序（未连上向量服务）"}` : "正在搜索…"}</p>}
      </header>
      <div className="page-body">
        {error ? <p className="error-text">{error}</p> : null}
        {found && !found.results.length && !found.chunks.length ? (
          <p className="empty">没有找到和「{query}」相关的{narrowed ? "符合筛选的会话" : "会话、现状或待办"}。{span ? "去掉时间词可搜全部日期。" : `换个说法${narrowed ? "、放宽筛选" : "或更短的关键词"}再试。`}</p>
        ) : null}
        {found?.chunks.length ? (
          <ul className="rows">
            {found.chunks.map((chunk, index) => (
              <li key={`${chunk.session}-${index}`}>
                <button type="button" className="row tall" onClick={() => onNavigate({ page: "project", id: chunk.project_id || UNASSIGNED, tab: "sessions", session: chunk.session })}>
                  <span className="row-line">
                    <span className="kind-tag">会话</span>
                    <span className="row-project">{nameOf(chunk.project_id)}</span>
                    <span className="row-main muted">{chunk.day} · 第 {chunk.turn} 轮</span>
                  </span>
                  {chunk.header ? <span className="chunk-header">{chunk.header}</span> : null}
                  <span className="chunk-text">{chunk.text}</span>
                </button>
              </li>
            ))}
          </ul>
        ) : null}
        <ul className="rows">
          {found?.results.map((result) => (
            <li key={`${result.path}-${result.title}`}>
              <button type="button" className="row tall" onClick={() => onNavigate({ page: "project", id: result.project_id || UNASSIGNED, tab: result.kind === "现状" ? "state" : "todo" })}>
                <span className="row-line">
                  <span className="kind-tag">{result.kind}</span>
                  <span className="row-project">{nameOf(result.project_id)}</span>
                  <span className="row-main">{result.title}</span>
                </span>
                <span className="row-excerpt">{result.excerpt}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

/** Narrowing the archive's sessions by host, skill, model or changed file, and whether sub-agents count. */
function Filters({ filters, onChange }: { filters: SearchFilters; onChange: (change: SearchFilters) => void }) {
  const [names, setNames] = useState<{ skills: string[]; models: string[] }>({ skills: [], models: [] });
  const [file, setFile] = useState(filters.file ?? "");
  useEffect(() => {
    let current = true;
    api.insights(0, "").then(
      (found) => { if (current) setNames({ skills: found.skills.map((item) => item.name), models: found.models.map((item) => item.name) }); },
      () => {}  // the lists only help pick; typing still searches
    );
    return () => { current = false; };
  }, []);
  useEffect(() => setFile(filters.file ?? ""), [filters.file]);
  const choice = (label: string, key: "host" | "skill" | "model", options: readonly string[], labelFor?: (value: string) => string) => (
    <select className="input" value={filters[key] ?? ""} onChange={(event) => onChange({ [key]: event.target.value })} aria-label={label}>
      <option value="">{`全部${label}`}</option>
      {options.map((value) => <option key={value} value={value}>{labelFor ? labelFor(value) : value}</option>)}
    </select>
  );
  return (
    <div className="filters" role="group" aria-label="筛选会话">
      {choice("宿主", "host", HOSTS, hostName)}
      {choice("技能", "skill", names.skills)}
      {choice("模型", "model", names.models)}
      <form onSubmit={(event) => { event.preventDefault(); onChange({ file: file.trim() }); }}>
        <input className="input" value={file} onChange={(event) => setFile(event.target.value)} onBlur={() => file.trim() !== (filters.file ?? "") && onChange({ file: file.trim() })}
          placeholder="改过的文件" aria-label="改过的文件名或路径片段" />
      </form>
      <label><input type="checkbox" checked={Boolean(filters.nested)} onChange={(event) => onChange({ nested: event.target.checked })} />含子代理和委派任务</label>
    </div>
  );
}

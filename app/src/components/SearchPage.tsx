import { useEffect, useState } from "react";
import { api, errorText } from "../api";
import { UNASSIGNED, type Project, type SearchResponse, type View } from "../types";

type Props = { search: Extract<View, { page: "search" }>; projects: Project[]; onNavigate: (view: View) => void };

export function SearchPage({ search, projects, onNavigate }: Props) {
  const { query } = search;
  const [outcome, setOutcome] = useState<SearchResponse | string | null>(null);
  const failed = typeof outcome === "string";
  const found = failed ? null : outcome;
  const error = failed ? outcome : "";
  // Keyed on the view object, so submitting the same words again searches again.
  useEffect(() => {
    let current = true;
    setOutcome(null);
    api.search(search.query).then(
      (next) => { if (current) setOutcome(next); },
      (reason) => { if (current) setOutcome(errorText(reason)); }
    );
    return () => { current = false; };
  }, [search]);
  const nameOf = (id: string) => projects.find((project) => project.id === (id || UNASSIGNED))?.name ?? id;

  return (
    <div className="page">
      <header className="page-header">
        <h1>搜索「{query}」</h1>
        {error ? null : <p className="muted">{found ? `${found.chunks.length + found.results.length} 条结果${found.semantic ? "" : "，当前只按关键词排序（未连上向量服务）"}` : "正在搜索…"}</p>}
      </header>
      <div className="page-body">
        {error ? <p className="error-text">{error}</p> : null}
        {found && !found.results.length && !found.chunks.length ? <p className="empty">没有找到和「{query}」相关的会话、现状或待办。换个说法或更短的关键词再试。</p> : null}
        {found?.chunks.length ? (
          <ul className="rows">
            {found.chunks.map((chunk, index) => (
              <li key={`${chunk.session}-${index}`}>
                <button type="button" className="row tall" onClick={() => onNavigate({ page: "project", id: chunk.project_id || UNASSIGNED, tab: "sessions", session: chunk.session })}>
                  <span className="row-line">
                    <span className="kind-tag">会话</span>
                    <span className="row-project">{nameOf(chunk.project_id)}</span>
                    <span className="row-main muted">{chunk.day}</span>
                  </span>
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

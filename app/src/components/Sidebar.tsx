import { useState } from "react";
import { ArrowClockwise, ChartBar, Gauge, MagnifyingGlass, Plus, SquaresFour } from "@phosphor-icons/react";
import { BrandMark } from "./BrandMark";
import { UNASSIGNED, type Overview, type Project, type View } from "../types";

type Props = {
  overview: Overview | null;
  view: View;
  onNavigate: (view: View) => void;
  onCreate: () => void;
  onRefresh: () => void;
};

export function Sidebar({ overview, view, onNavigate, onCreate, onRefresh }: Props) {
  const [query, setQuery] = useState("");
  const projects = overview?.projects ?? [];
  const named = projects.filter((project) => project.id !== UNASSIGNED);
  const unassigned = projects.find((project) => project.id === UNASSIGNED);
  const current = view.page === "project" ? view.id : "";

  const row = (project: Project) => {
    const due = project.todos.filter((todo) => todo.due).length;
    return (
      <li key={project.id}>
        <button type="button" className={`nav-row${current === project.id ? " active" : ""}`} aria-current={current === project.id ? "page" : undefined}
          onClick={() => onNavigate({ page: "project", id: project.id, tab: "state" })}>
          <span className="nav-label">{project.name}</span>
          {due ? <span className="count" title={`${due} 条待办已到时机`}>{due}</span> : null}
        </button>
      </li>
    );
  };

  return (
    <aside className="sidebar">
      <div className="brand"><BrandMark /><span>记忆统筹</span></div>
      <form className="search" role="search" onSubmit={(event) => {
        event.preventDefault();
        if (query.trim()) onNavigate({ page: "search", query: query.trim() });
      }}>
        <MagnifyingGlass size={16} aria-hidden="true" />
        <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索记忆" aria-label="搜索会话、现状和待办" />
      </form>
      <nav className="nav" aria-label="记忆">
        <button type="button" className={`nav-row${view.page === "overview" ? " active" : ""}`} onClick={() => onNavigate({ page: "overview" })}>
          <SquaresFour size={16} aria-hidden="true" /><span className="nav-label">总览</span>
        </button>
        <button type="button" className={`nav-row${view.page === "insights" ? " active" : ""}`} onClick={() => onNavigate({ page: "insights" })}>
          <ChartBar size={16} aria-hidden="true" /><span className="nav-label">统计洞察</span>
        </button>
        <div className="nav-heading">
          <span>项目</span>
          <button type="button" className="icon-button" onClick={onCreate} aria-label="新建项目" title="新建项目"><Plus size={16} /></button>
        </div>
        <ul>{named.map(row)}</ul>
        {unassigned ? <ul className="nav-unassigned">{row(unassigned)}</ul> : null}
      </nav>
      <div className="sidebar-foot">
        <button type="button" className={`nav-row${view.page === "system" ? " active" : ""}`} onClick={() => onNavigate({ page: "system" })}>
          <Gauge size={16} aria-hidden="true" /><span className="nav-label">系统</span>
        </button>
        <button type="button" className="icon-button" onClick={onRefresh} aria-label="重新读取" title="重新读取"><ArrowClockwise size={16} /></button>
      </div>
    </aside>
  );
}

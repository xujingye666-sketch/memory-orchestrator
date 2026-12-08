import { WarningCircle } from "@phosphor-icons/react";
import { describeCondition } from "../todo";
import type { Overview, View } from "../types";
import { HostTag } from "./HostTag";

const RECENT_DAYS = 7;

export function OverviewPage({ overview, onNavigate }: { overview: Overview; onNavigate: (view: View) => void }) {
  const { projects, today, state_max_bytes: maxBytes } = overview;
  const due = projects.map((project) => ({ project, todos: project.todos.filter((todo) => todo.due) })).filter((group) => group.todos.length);
  const dueCount = due.reduce((sum, group) => sum + group.todos.length, 0);
  const since = new Date(Date.parse(today) - RECENT_DAYS * 86_400_000).toISOString().slice(0, 10);
  const recent = projects.flatMap((project) => project.archived.filter((item) => !item.parent && item.last_active.slice(0, 10) > since).map((item) => ({ project, item })))
    .sort((a, b) => b.item.last_active.localeCompare(a.item.last_active));
  const issues = projects.flatMap((project) => [
    ...(project.state_bytes === null ? [{ project, tab: "state" as const, text: "还没有现状" }] : []),
    ...(project.state_bytes !== null && project.state_bytes > maxBytes ? [{ project, tab: "state" as const, text: `现状已达 ${project.state_bytes} 字节，超过 ${maxBytes} 的上限` }] : []),
    ...project.todo_errors.map((error) => ({ project, tab: "todo" as const, text: `待办${error}` }))
  ]);

  return (
    <div className="page">
      <header className="page-header">
        <h1>总览</h1>
        <p className="muted">{today} · {projects.length - 1} 个项目</p>
      </header>
      <div className="page-body">
        {issues.length ? (
          <section className="section">
            <h2>需要留意</h2>
            <ul className="rows">
              {issues.map((issue, index) => (
                <li key={index}>
                  <button type="button" className="row warning" onClick={() => onNavigate({ page: "project", id: issue.project.id, tab: issue.tab })}>
                    <WarningCircle size={16} aria-hidden="true" />
                    <span className="row-project">{issue.project.name}</span>
                    <span className="row-main">{issue.text}</span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        <section className="section">
          <h2>到时机的待办 <span className="muted">{dueCount}</span></h2>
          {due.length ? due.map(({ project, todos }) => (
            <div className="group" key={project.id}>
              <button type="button" className="group-title" onClick={() => onNavigate({ page: "project", id: project.id, tab: "todo" })}>
                {project.name}
                {project.todos.length > todos.length ? <span className="muted">另有 {project.todos.length - todos.length} 条等待中</span> : null}
              </button>
              <ul className="rows">
                {todos.map((todo) => (
                  <li key={todo.line}>
                    <button type="button" className="row" onClick={() => onNavigate({ page: "project", id: project.id, tab: "todo" })}>
                      <span className="row-main">{todo.text}</span>
                      <span className="row-meta">{describeCondition(todo)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )) : <p className="empty">目前没有到时机的待办。带起始日的待办，到了那天就会出现在这里。</p>}
        </section>

        <section className="section">
          <h2>最近 {RECENT_DAYS} 天的会话 <span className="muted">{recent.length}</span></h2>
          {recent.length ? (
            <ul className="rows">
              {recent.map(({ project, item }) => (
                <li key={item.session}>
                  <button type="button" className="row" onClick={() => onNavigate({ page: "project", id: project.id, tab: "sessions", session: item.session })}>
                    <span className="row-date">{item.last_active.slice(5, 10)}</span>
                    <span className="row-project">{project.name}</span>
                    <span className="row-main">{item.title}</span>
                    <HostTag host={item.host} />
                  </button>
                </li>
              ))}
            </ul>
          ) : <p className="empty">最近 {RECENT_DAYS} 天没有会话。后台每 15 分钟把新会话存到这里。</p>}
        </section>
      </div>
    </div>
  );
}

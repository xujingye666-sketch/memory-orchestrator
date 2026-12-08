import { useEffect, useState } from "react";
import { api, errorText } from "../api";
import type { Insights, Project, Ranked } from "../types";
import { ROLE_NAMES, tokenCount } from "../format";
import { hostName } from "./HostTag";

const PERIODS = [[7, "近 7 天"], [30, "近 30 天"], [0, "全部"]] as const;
const SHOWN = 12;

const percent = (part: number, whole: number) => whole ? `${Math.round(part * 100 / whole)}%` : "—";

export function InsightsPage({ projects }: { projects: Project[] }) {
  const [days, setDays] = useState<number>(30);
  const [project, setProject] = useState("");
  const [outcome, setOutcome] = useState<Insights | string | null>(null);
  useEffect(() => {
    let current = true;
    setOutcome(null);
    api.insights(days, project).then(
      (found) => { if (current) setOutcome(found); },
      (reason) => { if (current) setOutcome(errorText(reason)); }
    );
    return () => { current = false; };
  }, [days, project]);
  const found = typeof outcome === "string" ? null : outcome;
  const own = found?.sessions.own ?? 0;
  const nested = (["subagent", "delegate", "side"] as const).filter((role) => found?.sessions[role])
    .map((role) => `${ROLE_NAMES[role]} ${found?.sessions[role]}`);

  return (
    <div className="page">
      <header className="page-header">
        <div className="page-title">
          <h1>统计洞察</h1>
          <div className="actions">
            <div className="segmented" role="radiogroup" aria-label="时间范围">
              {PERIODS.map(([value, label]) => (
                <label key={value} className={days === value ? "active" : ""}>
                  <input type="radio" name="period" checked={days === value} onChange={() => setDays(value)} />{label}
                </label>
              ))}
            </div>
            <select className="input" value={project} onChange={(event) => setProject(event.target.value)} aria-label="项目">
              <option value="">全部项目</option>
              {projects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </div>
        </div>
        <p className="muted">{found ? `${own} 个会话${nested.length ? `，另有 ${nested.join("、")}（一并计入）` : ""}` : "正在统计…"}</p>
      </header>
      <div className="page-body">
        {typeof outcome === "string" ? <p className="error-text">{outcome}</p> : null}
        {found ? (
          <>
            <section className="section">
              <h2>记忆系统</h2>
              <Health health={found.health} />
            </section>
            <RankedList title="技能" unit="次" items={found.skills} empty="这段时间没有会话用过技能。" />
            <RankedList title="MCP 服务" unit="次调用" items={found.mcp} empty="这段时间没有调用 MCP 工具。" />
            <RankedList title="工具" unit="次调用" items={found.tools} empty="这段时间没有工具调用记录。" />
            <RankedList title="模型" unit="次调用" items={found.models} empty="这段时间的会话没有记下模型。" />
            <section className="section">
              <h2>Token 用量</h2>
              <TokenTable tokens={found.tokens} />
            </section>
          </>
        ) : null}
      </div>
    </div>
  );
}

function Health({ health }: { health: Insights["health"] }) {
  if (!health.sessions) return <p className="empty">这段时间没有开过接入记忆的会话。</p>;
  const rows = [
    ["写了记忆", percent(health.wrote, health.sessions), `${health.wrote} / ${health.sessions} 个会话`],
    ["查了存档", percent(health.retrieved, health.sessions), `${health.retrieved} / ${health.sessions} 个会话`],
    ["记忆指针被展开", percent(health.expanded, health.pointers), `${health.expanded} / ${health.pointers} 条指针`],
    ["提醒后 15 分钟内补写", percent(health.answered, health.nudges), `${health.answered} / ${health.nudges} 次提醒`]
  ];
  return (
    <table className="table">
      <tbody>
        {rows.map(([name, share, detail]) => (
          <tr key={name}><td>{name}</td><td className="number">{share}</td><td className="muted number">{detail}</td></tr>
        ))}
      </tbody>
    </table>
  );
}

function RankedList({ title, unit, items, empty }: { title: string; unit: string; items: Ranked[]; empty: string }) {
  const [all, setAll] = useState(false);
  const top = items[0]?.count ?? 0;
  const shown = all ? items : items.slice(0, SHOWN);
  return (
    <section className="section">
      <h2>{title} <span className="muted">{items.length}</span></h2>
      {items.length ? (
        <>
          <ul className="rows ranked">
            {shown.map((item) => (
              <li key={item.name} className="ranked-row">
                <span className="row-main mono">{item.name}</span>
                <span className="ranked-bar" aria-hidden="true"><span style={{ width: `${Math.max(item.count * 100 / top, 2)}%` }} /></span>
                <span className="row-meta number">{item.count} {unit}</span>
                <span className="row-meta number ranked-sessions">{item.sessions} 个会话</span>
              </li>
            ))}
          </ul>
          {items.length > SHOWN ? (
            <button type="button" className="button ghost add-button" onClick={() => setAll(!all)}>{all ? "收起" : `显示全部 ${items.length} 项`}</button>
          ) : null}
        </>
      ) : <p className="empty">{empty}</p>}
    </section>
  );
}

function TokenTable({ tokens }: { tokens: Insights["tokens"] }) {
  const hosts = Object.entries(tokens).filter(([, used]) => (used.input ?? 0) + (used.cached ?? 0) + (used.output ?? 0));
  if (!hosts.length) return <p className="empty">这段时间的会话没有记下 Token 用量。</p>;
  const sum = (key: "input" | "cached" | "output") => hosts.reduce((total, [, used]) => total + (used[key] ?? 0), 0);
  return (
    <table className="table">
      <thead><tr><th>宿主</th><th className="number">输入（未走缓存）</th><th className="number">缓存命中</th><th className="number">输出</th></tr></thead>
      <tbody>
        {hosts.map(([host, used]) => (
          <tr key={host}>
            <td>{hostName(host)}</td>
            <td className="number">{tokenCount(used.input)}</td>
            <td className="number">{tokenCount(used.cached)}</td>
            <td className="number">{tokenCount(used.output)}</td>
          </tr>
        ))}
        {hosts.length > 1 ? (
          <tr><td className="muted">合计</td><td className="number">{tokenCount(sum("input"))}</td><td className="number">{tokenCount(sum("cached"))}</td>
            <td className="number">{tokenCount(sum("output"))}</td></tr>
        ) : null}
      </tbody>
    </table>
  );
}

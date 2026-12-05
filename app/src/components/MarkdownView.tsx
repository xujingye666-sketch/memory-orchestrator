import { Fragment, type ReactNode } from "react";

function inline(text: string): ReactNode[] {
  return text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g).filter(Boolean).map((part, index) => {
    if (part.startsWith("`") && part.endsWith("`")) return <code key={index}>{part.slice(1, -1)}</code>;
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>;
    return <Fragment key={index}>{part}</Fragment>;
  });
}

/** The small Markdown subset the Vault uses: headings, lists, quotes, code blocks, inline code and bold. */
export function MarkdownView({ content, skipTitle = false }: { content: string; skipTitle?: boolean }) {
  const blocks: ReactNode[] = [];
  let list: ReactNode[] = [];
  let code: string[] | null = null;
  const flushList = (key: number) => {
    if (list.length) blocks.push(<ul key={`list-${key}`}>{list}</ul>);
    list = [];
  };
  const lines = content.replaceAll("\r\n", "\n").split("\n");
  lines.forEach((line, index) => {
    if (line.startsWith("```")) {
      if (code) {
        blocks.push(<pre key={index}><code>{code.join("\n")}</code></pre>);
        code = null;
      } else {
        flushList(index);
        code = [];
      }
      return;
    }
    if (code) {
      code.push(line);
      return;
    }
    const item = line.match(/^(\s*)(?:[-*+]|\d+\.)\s+(.+)$/);
    if (item) {
      list.push(<li key={index} className={item[1].length >= 2 ? "nested" : undefined}>{inline(item[2])}</li>);
      return;
    }
    flushList(index);
    const heading = line.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      if (heading[1].length === 1 && skipTitle) return;
      const Tag = (["h1", "h2", "h3", "h4"] as const)[heading[1].length - 1];
      blocks.push(<Tag key={index}>{inline(heading[2])}</Tag>);
    } else if (line.startsWith(">")) {
      blocks.push(<blockquote key={index}>{inline(line.replace(/^>\s?/, ""))}</blockquote>);
    } else if (/^---+$/.test(line.trim())) {
      blocks.push(<hr key={index} />);
    } else if (line.trim()) {
      blocks.push(<p key={index}>{inline(line)}</p>);
    }
  });
  flushList(lines.length);
  // forEach's closure assigns `code`, which TypeScript's narrowing cannot see.
  const unclosed = code as string[] | null;
  if (unclosed) blocks.push(<pre key="code-end"><code>{unclosed.join("\n")}</code></pre>);
  return <div className="markdown">{blocks}</div>;
}

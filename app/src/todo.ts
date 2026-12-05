// 待办.md as an editable list. The format is defined by the Vault's AGENTS.md;
// memoryctl save stays the judge, this only reads and writes the lines.
import type { TodoKind } from "./types";

export type TodoFields = { kind: TodoKind; value: string; text: string };

/**
 * One item. `text` leaves out the `（记于 YYYY-MM-DD）` the Runtime appends on save; `line` is the item as the
 * file has it, written back unchanged so an untouched item keeps its date. New and edited items have no `line`,
 * so the Runtime stamps them with the day of the save.
 */
export type TodoItem = TodoFields & { line?: string };

const LINE = /^- (?:\[([^\s\]]+) ([^\]]+)\] )?(\S.*)$/;
const NOTED = /\s*（记于 \d{4}-\d{2}-\d{2}）$/;
export const KINDS: TodoKind[] = ["", "起始日", "话题"];

/** The heading and items of a 待办 file, or null when some line is not an item (then only whole-file editing is safe). */
export function parseTodoFile(text: string): { heading: string; items: TodoItem[] } | null {
  const lines = text.replaceAll("\r\n", "\n").split("\n").filter((line) => line.trim());
  const heading = lines[0]?.startsWith("# ") ? lines.shift()! : "";
  const items: TodoItem[] = [];
  for (const raw of lines) {
    const line = raw.trimEnd();
    const match = line.match(LINE);
    const kind = (match?.[1] ?? "") as TodoKind;
    if (!match || !KINDS.includes(kind)) return null;
    items.push({ kind, value: (match[2] ?? "").trim(), text: match[3].replace(NOTED, ""), line });
  }
  return { heading, items };
}

/** The item's line in the file; the Runtime reports each 待办 by this line. */
export const todoLine = ({ kind, value, text, line }: TodoItem) => line ?? (kind ? `- [${kind} ${value}] ${text}` : `- ${text}`);

export function sameTodoFields(a: TodoFields, b: TodoFields): boolean {
  return a.kind === b.kind && a.value === b.value && a.text === b.text;
}

/** `item` after the form returned `next`: itself when nothing changed, otherwise a new line to be stamped again. */
export function reviseTodo(item: TodoItem, next: TodoFields): TodoItem {
  return sameTodoFields(item, next) ? item : { kind: next.kind, value: next.value, text: next.text };
}

export function serializeTodoFile(heading: string, items: TodoItem[]): string {
  return [heading, "", ...items.map(todoLine)].join("\n").trimEnd() + "\n";
}

/** How a condition reads in the list. */
export function describeCondition(item: Pick<TodoItem, "kind" | "value">): string {
  if (item.kind === "起始日") return `${item.value} 起`;
  if (item.kind === "话题") return `提到 ${item.value} 时`;
  return "每次开场";
}

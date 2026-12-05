const VERIFICATION_DATE = /（核于 \d{4}-\d{2}-\d{2}）$/;
// Matches Python str.rstrip() whitespace (excludes U+FEFF, which JS trimEnd strips).
const TRAILING_WS = /[ \t\n\r\f\v\x1c-\x1f\x85\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/;
// Matches Python str.splitlines(keepends=True) after \r\n and \r normalization.
const LINE_SPLIT = /([^\n\v\f\x1c-\x1f\x85\u2028\u2029]*[\n\v\f\x1c-\x1f\x85\u2028\u2029]?)/g;
const LINE_BREAK = /[\n\v\f\x1c-\x1f\x85\u2028\u2029]$/;
const FENCE_OPEN = /^(`{3,}|~{3,})/;
const encoder = new TextEncoder();

const rstrip = (value: string) => value.replace(TRAILING_WS, "");

/** Mirrors memoryctl's desktop_edits() normalization before save: strip trailing whitespace and end with one newline. */
export function normalizeDesktopState(text: string): string {
  if (!text) return "";
  return `${rstrip(text.replaceAll("\r\n", "\n").replaceAll("\r", "\n"))}\n`;
}

/** Mirrors memoryctl's UTF-8 count, excluding trailing verification dates on list items outside code fences. */
export function stateBytes(text: string): number {
  let fenceChar = "";
  let fenceLen = 0;
  const normalized = text.replaceAll("\r\n", "\n").replaceAll("\r", "\n");
  let stripped = "";
  for (const match of normalized.matchAll(LINE_SPLIT)) {
    const rawLine = match[0];
    if (!rawLine) continue;
    const ending = LINE_BREAK.exec(rawLine)?.[0] ?? "";
    const line = ending ? rawLine.slice(0, -ending.length) : rawLine;
    const trimmed = rstrip(line);
    if (fenceChar) {
      if (trimmed.startsWith(fenceChar.repeat(fenceLen)) && !trimmed.replaceAll(fenceChar, "")) {
        fenceChar = "";
        fenceLen = 0;
      }
      stripped += rawLine;
      continue;
    }
    const fence = FENCE_OPEN.exec(trimmed);
    if (fence) {
      fenceChar = fence[1][0];
      fenceLen = fence[1].length;
      stripped += rawLine;
      continue;
    }
    if (!line.startsWith("- ")) {
      stripped += rawLine;
      continue;
    }
    stripped += rstrip(trimmed.replace(VERIFICATION_DATE, "")) + ending;
  }
  return encoder.encode(stripped).length;
}

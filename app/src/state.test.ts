import { expect, test } from "vitest";
import { normalizeDesktopState, stateBytes } from "./state";

test("stateBytes excludes trailing verification dates outside code fences", () => {
  const plain = "# 阿尔法：现状\n\n## 环境事实\n\n- 网卡故障。\n\n```\n- 示例（核于 2026-12-03）\n```\n\n~~~\n- 波浪示例（核于 2026-12-03）\n~~~\n";
  const stamped = plain.replace("- 网卡故障。", "- 网卡故障。（核于 2026-12-03）");
  expect(stateBytes(stamped)).toBe(new TextEncoder().encode(plain).length);
});

test("stateBytes matches Python line breaks and preserves U+FEFF like str.rstrip", () => {
  const withBom = "# 阿尔法：现状\n\n- 含零宽字符\ufeff\n";
  expect(stateBytes(withBom)).toBe(new TextEncoder().encode(withBom).length);

  const withLineSep = "# 阿尔法：现状\n\n- 第一行\u2028普通正文（核于 2026-12-03）\n";
  expect(stateBytes(withLineSep)).toBe(new TextEncoder().encode(withLineSep).length);
});

test("normalizeDesktopState matches desktop save trailing newline normalization", () => {
  const saved = "# 阿尔法：现状\n\n- 网卡故障。\n";
  expect(stateBytes(normalizeDesktopState(""))).toBe(0);
  expect(stateBytes(normalizeDesktopState(saved.trimEnd()))).toBe(new TextEncoder().encode(saved).length);
  expect(stateBytes(normalizeDesktopState(`${saved}\n\n   `))).toBe(new TextEncoder().encode(saved).length);
  // Raw stateBytes preserves trailing blank lines on already-saved files to match memoryctl check.
  expect(stateBytes(`${saved}\n`)).toBe(new TextEncoder().encode(`${saved}\n`).length);
});

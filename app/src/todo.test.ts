import { expect, test } from "vitest";
import { parseTodoFile, reviseTodo, serializeTodoFile, todoLine } from "./todo";

const STAMPED = "# 阿尔法：待办\n\n- 补重试（记于 2026-11-01）\n- [起始日 2026-11-20] 续费 （记于 2026-11-02）\n- [话题 部署、上线] 跑冒烟（记于 2026-11-03）\n";

test("the 记于 date is not part of the text, and reordering or completing keeps the other lines byte for byte", () => {
  const { heading, items } = parseTodoFile(STAMPED)!;
  expect(items.map((item) => item.text)).toEqual(["补重试", "续费", "跑冒烟"]);
  // The overview reports each item by its whole line, date included.
  expect(todoLine(items[1])).toBe("- [起始日 2026-11-20] 续费 （记于 2026-11-02）");
  expect(serializeTodoFile(heading, [items[2], items[0]])).toBe(
    "# 阿尔法：待办\n\n- [话题 部署、上线] 跑冒烟（记于 2026-11-03）\n- 补重试（记于 2026-11-01）\n");
});

test("an edited item drops its date so the Runtime stamps the day of the save; an unchanged one keeps it", () => {
  const [item] = parseTodoFile(STAMPED)!.items;
  expect(todoLine(reviseTodo(item, { kind: "", value: "", text: "补重试" }))).toBe("- 补重试（记于 2026-11-01）");
  expect(todoLine(reviseTodo(item, { kind: "", value: "", text: "补重试，三次为限" }))).toBe("- 补重试，三次为限");
  expect(todoLine(reviseTodo(item, { kind: "起始日", value: "2026-12-01", text: "补重试" }))).toBe("- [起始日 2026-12-01] 补重试");
});

test("a 待办 file round-trips through the list editor", () => {
  const text = "# 阿尔法：待办\n\n- 补重试\n- [起始日 2026-11-01] 续费\n- [话题 部署、上线] 跑冒烟\n";
  const parsed = parseTodoFile(text)!;
  expect(parsed.items.map((item) => item.kind)).toEqual(["", "起始日", "话题"]);
  expect(serializeTodoFile(parsed.heading, parsed.items)).toBe(text);
});

test("a file with a line that is not an item is left to whole-file editing", () => {
  expect(parseTodoFile("# 阿尔法：待办\n\n- 补重试\n  续行\n")).toBeNull();
  expect(parseTodoFile("# 阿尔法：待办\n\n- [某天 2026-01-01] 写错的条件\n")).toBeNull();
  expect(parseTodoFile("# 阿尔法：待办\n\n- [会话 +3] 已经没有的条件\n")).toBeNull();
});

test("an empty 待办 keeps only its heading", () => {
  expect(serializeTodoFile("# 阿尔法：待办", [])).toBe("# 阿尔法：待办\n");
});

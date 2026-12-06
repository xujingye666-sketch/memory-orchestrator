"""The Vault's shape: projects, their 现状 / 待办 files, 待办 conditions, and Git.

    项目/README.md                      project table: 项目名称 | project_id | 本机目录 | 职责
    项目/<project_id>/现状.md            environment facts and work in hand, rewritten in place as they change, at most 1.5 KB
    项目/<project_id>/待办.md            one `- ` line per item, optional condition first
    无归属/现状.md, 待办.md               the same for work outside every project
    排除目录.md                          `- ` lines of directories whose sessions stay out of memory
"""
from __future__ import annotations

import contextlib
import datetime as dt
import re
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import memory_config as config
import memory_state as state


PROJECTS = "项目"
UNASSIGNED_ID = "unassigned"
UNASSIGNED_NAME = "无归属"
STATE = "现状.md"
TODO = "待办.md"
TABLE = f"{PROJECTS}/README.md"
EXCLUDED = "排除目录.md"
EXCLUDED_HEADER = "# 排除目录\n\n这些目录下的会话不进记忆：不注入、不提醒、不存档。\n"
STATE_MAX_BYTES = 1536
STATE_FACTS_HEADING = "## 环境事实"
STATE_DOING_HEADING = "## 正在做"
STATE_SECTIONS = (STATE_FACTS_HEADING, STATE_DOING_HEADING)

# Windows absolute paths may hold spaces; forbidding `:` after the drive also catches two paths pasted without `；`.
WINDOWS_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^<>:\"|?*；;\r\n]*[^<>:\"|?*；;\r\n\s])?")
_LEGACY_PATH_RE = re.compile(r"[A-Za-z]:\\[^；;，,\s|]+")
TABLE_HEADER = "| 项目名称 | project_id | 本机目录 | 职责 |"
TABLE_DIVIDER = "| --- | --- | --- | --- |"
# `- [起始日 2026-10-10] 正文`, `- [话题 甲、乙] 正文`
TODO_RE = re.compile(r"^- (?:\[(?P<kind>[^\s\]]+) (?P<value>[^\]]+)\] )?(?P<text>\S.*)$")
TODO_KINDS = ("起始日", "话题")
PROJECT_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
KEYWORD_SPLIT_RE = re.compile(r"\s*[、,，;；]\s*")
# `- 正文（记于 2026-11-04）`: when the item was written, or last confirmed to the user's liking.
NOTED_RE = re.compile(r"（记于 (\d{4}-\d{2}-\d{2})）$")
TODO_ASK_DAYS = 10
# `- 正文（核于 2026-12-03）`: when a 现状 item was last written, changed, or confirmed still true.
# Match any digit-leading `（核于 ...）` suffix so typos like `2026-1-20` are rejected rather than stamped twice.
VERIFIED_RE = re.compile(r"（核于\s*([0-9][^）]*)）$")
VERIFIED_DATE_RE = re.compile(r"（核于 \d{4}-\d{2}-\d{2}）$")
ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
FENCE_RE = re.compile(r"^(`{3,}|~{3,})")
STATE_FACT_DAYS = 7
STATE_DOING_DAYS = 3
STATE_SECTION_DAYS = {STATE_FACTS_HEADING: STATE_FACT_DAYS, STATE_DOING_HEADING: STATE_DOING_DAYS}
# A 现状 line that tells what happened rather than how things stand: a date with a word of the telling.
HISTORY_RE = re.compile(r"(?<!\d)\d{1,2}-\d{1,2}(?!\d).*(发现|改回|改成|决定|当时|原因|曾经|修复|查明)")


def root() -> Path:
    return config.vault_root()


@dataclass(frozen=True)
class Project:
    name: str
    project_id: str
    paths: tuple[str, ...] = ()
    summary: str = ""

    @cached_property
    def directories(self) -> tuple[str, ...]:
        """The table paths normalized for directory matching."""
        return tuple(path.casefold() for path in self.paths)

    @property
    def rel_dir(self) -> str:
        return UNASSIGNED_NAME if self.project_id == UNASSIGNED_ID else f"{PROJECTS}/{self.project_id}"

    def rel(self, name: str) -> str:
        return f"{self.rel_dir}/{name}"


UNASSIGNED = Project(UNASSIGNED_NAME, UNASSIGNED_ID)


def clean_directory(value: str) -> str:
    """Trim quotes/whitespace, normalize slashes, and keep the trailing slash only on a drive root."""
    text = str(value or "").strip().strip('"').replace("/", "\\")
    while text.endswith("\\") and len(text) > 3:
        text = text[:-1]
    return text


def normalize_directory(value: str) -> str:
    return clean_directory(value).casefold()


def split_directories(directories: Iterable[str] | str) -> list[str]:
    """Flatten a directory cell or list of inputs on `；`/`;`, preserving written case after cleaning."""
    raw_items = (directories,) if isinstance(directories, str) else directories
    parts: list[str] = []
    for item in raw_items:
        for part in re.split("[；;]", str(item)):
            cleaned = clean_directory(part)
            if cleaned:
                parts.append(cleaned)
    return parts


def table_cells(line: str) -> list[str]:
    """The cells of one project-table row, [] for any other line."""
    line = line.strip()
    return [cell.strip() for cell in line.strip("|").split("|")] if line.startswith("|") else []


def _table_divider(cells: list[str]) -> bool:
    return all(re.fullmatch(r":?-+:?", cell) for cell in cells)


def table_rows(text: str) -> tuple[int, list[tuple[int, list[str]]]]:
    """The last table line (0 without a header) and numbered project rows, including malformed rows."""
    end = 0
    rows: list[tuple[int, list[str]]] = []
    for number, line in enumerate(text.splitlines(), 1):
        cells = table_cells(line)
        if cells[1:2] == ["project_id"]:
            end = number
        elif cells:
            if end:
                end = number
            if _table_divider(cells):
                continue
            rows.append((number, cells))
    return end, rows


def projects(table: str | None = None) -> list[Project]:
    """The rows of the project table (the Vault's, or this text of one); 无归属 is not among them."""
    rows: list[Project] = []
    for _, cells in table_rows(read(TABLE) if table is None else table)[1]:
        if len(cells) != 4 or not PROJECT_ID_RE.fullmatch(cells[1]) or cells[1] == UNASSIGNED_ID:
            continue
        paths = tuple(path for path in split_directories(cells[2]) if WINDOWS_PATH_RE.fullmatch(path))
        rows.append(Project(cells[0], cells[1], paths, cells[3]))
    return rows


def keep_directories(before: str, after: str, in_use: list[str]) -> tuple[str, list[str]]:
    """The table text `after`, and what was kept: a row whose directory moved (it lost one and gained one) keeps
    the old one while it holds a directory in use and no other row has taken it, so the sessions archived there
    stay with their project.  A directory dropped with none added is gone as asked."""
    old = {row.project_id: row for row in projects(before)}
    rows = projects(after)
    first_by_id: dict[str, Project] = {}
    for row in rows:
        first_by_id.setdefault(row.project_id, row)
    used = [normalize_directory(directory) for directory in in_use]
    lines = after.splitlines()
    kept: list[str] = []
    for number, cells in table_rows(after)[1]:
        project_id = cells[1] if len(cells) > 1 else ""
        row = first_by_id.get(project_id)
        previous = old.get(project_id)
        if row is None or previous is None or set(row.directories) <= set(previous.directories):
            continue
        restore = [path for path, directory in zip(previous.paths, previous.directories)
                   if directory not in row.directories
                   and any(contains(directory, item) for item in used)
                   and not any(directory in each.directories for each in rows if each is not row)]
        if restore:
            lines[number - 1] = table_row(row.name, row.project_id, [*row.paths, *restore], row.summary)[0]
            kept.extend(f"{row.name}：{path}" for path in restore)
    return ("\n".join(lines) + "\n" if kept else after), kept


def table_row(name: str, project_id: str, directories: Iterable[str] | str, summary: str = "") -> tuple[str, list[str]]:
    """A project-table row, and why it cannot be one."""
    name, summary = name.strip(), summary.strip()
    problems = []
    if not name or any(char in name for char in "|\n\r"):
        problems.append("项目名称不能为空，也不能含「|」或换行")
    if not PROJECT_ID_RE.fullmatch(project_id) or project_id == UNASSIGNED_ID:
        problems.append(f"project_id 只能用小写字母、数字和连字符，且不能是 {UNASSIGNED_ID}")
    raw_items = (directories,) if isinstance(directories, str) else directories
    cleaned: list[str] = []
    seen_dirs: set[str] = set()
    for item in raw_items:
        text = str(item)
        if any(char in text for char in "|\n\r"):
            problems.append("「本机目录」不能含「|」或换行")
            continue
        for path in split_directories(text):
            if not WINDOWS_PATH_RE.fullmatch(path):
                problems.append(f"「本机目录」中的「{path}」不是合法的本机绝对路径（如 D:\\项目）")
                continue
            key = path.casefold()
            if key not in seen_dirs:
                seen_dirs.add(key)
                cleaned.append(path)
    if not cleaned:
        problems.append("「本机目录」至少要填写一个本机绝对路径（如 D:\\项目）")
    if any(char in summary for char in "|\n\r"):
        problems.append("「职责」不能含「|」或换行")
    return f"| {name} | {project_id} | {'；'.join(cleaned)} | {summary} |", problems


def _legacy_table_header(lines: list[str]) -> int | None:
    return next((i for i, line in enumerate(lines) if len(cells := table_cells(line)) == 3 and cells[1] == "project_id"), None)


def _upgrade_table_text(text: str) -> str | None:
    """Convert a legacy 3-column project table (本机目录与职责) into 4 columns, or None if already 4 columns."""
    lines = text.splitlines()
    header_index = _legacy_table_header(lines)
    if header_index is None:
        return None
    lines[header_index] = TABLE_HEADER
    for i in range(header_index + 1, len(lines)):
        cells = table_cells(lines[i])
        if not cells:
            break
        if _table_divider(cells):
            lines[i] = TABLE_DIVIDER
            continue
        if len(cells) != 3:
            continue
        parts = [part.strip() for part in re.split("[；;]", cells[2])]
        paths: list[str] = []
        for part in parts:
            if not _LEGACY_PATH_RE.fullmatch(part):
                break
            paths.append(clean_directory(part))
        summary = "；".join(parts[len(paths):]).strip()
        lines[i] = f"| {cells[0]} | {cells[1]} | {'；'.join(paths)} | {summary} |"
    return "\n".join(lines) + "\n"


def needs_table_migration(text: str | None = None) -> bool:
    return _legacy_table_header((read(TABLE) if text is None else text).splitlines()) is not None


def migrate_table() -> bool:
    """Rewrite a legacy 3-column 项目/README.md to 4 columns and commit it; whether it changed."""
    original = file_bytes(TABLE)
    if original is None:
        return False
    upgraded = _upgrade_table_text(original.decode("utf-8"))
    if upgraded is None:
        return False
    if edited_paths(TABLE):
        raise RuntimeError(f"{TABLE} 有未提交的改动：先 save 或还原，再修复安装以升级项目表")
    commit_edits({TABLE: (original, upgraded.encode("utf-8"))}, "memory: 拆分项目表的本机目录与职责")
    return True


def contains(directory: str, target: str) -> bool:
    """Whether the normalized target is the normalized directory or inside it."""
    if not directory or not target:
        return False
    prefix = directory if directory.endswith("\\") else directory + "\\"
    return target == directory or target.startswith(prefix)


def project(project_id: str) -> Project | None:
    if project_id in ("", UNASSIGNED_ID):
        return UNASSIGNED
    return next((row for row in projects() if row.project_id == project_id), None)


def resolve(cwd: str, rows: list[Project] | None = None) -> Project:
    """The project whose longest directory contains cwd, else 无归属."""
    target = normalize_directory(cwd)
    best: tuple[int, Project] = (0, UNASSIGNED)
    for row in projects() if rows is None else rows:
        for directory in row.directories:
            if contains(directory, target) and len(directory) > best[0]:
                best = (len(directory), row)
    return best[1]


def excluded_directories(text: str | None = None) -> list[str]:
    """The directories of 排除目录.md as written."""
    lines = (read(EXCLUDED) if text is None else text).splitlines()
    return [path for line in lines if line.startswith("- ") and (path := line[2:].strip())]


def check_excluded(text: str) -> list[str]:
    """Format problems in 排除目录.md."""
    errors: list[str] = []
    lines = text.splitlines()
    first = next((number for number, line in enumerate(lines, 1) if line.strip()), 0)
    if first and not lines[first - 1].startswith("# "):
        errors.append("第一行要是一级标题")
    seen: dict[str, int] = {}
    in_list = False
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped or number == first:
            continue
        if line.startswith("- "):
            in_list = True
            path = clean_directory(line[2:])
            if not WINDOWS_PATH_RE.fullmatch(path):
                errors.append(f"第 {number} 行：不是合法的本机绝对路径（{line[2:].strip()}）")
                continue
            key = normalize_directory(path)
            if key in seen:
                errors.append(f"第 {number} 行：和第 {seen[key]} 行重复")
            else:
                seen[key] = number
        elif in_list or stripped.startswith("-"):
            errors.append(f"第 {number} 行：排除目录每行要写成「- <本机绝对路径>」")
    return errors


def excluded(cwd: str, directories: list[str] | None = None) -> bool:
    """Whether cwd lies in a directory of 排除目录.md, kept out of memory."""
    target = normalize_directory(cwd)
    return any(contains(normalize_directory(directory), target)
               for directory in (excluded_directories() if directories is None else directories))


def all_projects(table: str | None = None) -> list[Project]:
    return [*projects(table), UNASSIGNED]


def project_of(rel_path: str) -> Project | None:
    """The project a Vault-relative path belongs to."""
    parts = rel_path.split("/")
    if parts[0] == UNASSIGNED_NAME:
        return UNASSIGNED
    if parts[0] == PROJECTS and len(parts) > 2:
        return project(parts[1])
    return None


def read(rel_path: str) -> str:
    return read_text(root() / rel_path)


def machine_facts() -> str:
    """Read the 环境事实 of 无归属, which hold for the whole machine."""
    lines = iter(read(UNASSIGNED.rel(STATE)).splitlines())
    if not any(line.strip() == STATE_FACTS_HEADING for line in lines):
        return ""
    facts = []
    for line in lines:
        if line.startswith("#"):
            break
        if line.strip():
            facts.append(line)
    return "\n".join(facts)


def file_bytes(rel_path: str) -> bytes | None:
    try:
        return (root() / rel_path).read_bytes()
    except FileNotFoundError:
        return None


def read_text(path: Path) -> str:
    """The file's text, or "" when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def rel(path: Path) -> str:
    return path.resolve().relative_to(root().resolve()).as_posix()


def _split_stamp(text: str, pattern: re.Pattern[str]) -> tuple[str, dt.date | None, str]:
    """Return the body, valid date if any, and raw date if the suffix is invalid."""
    match = pattern.search(text)
    if not match:
        return text.rstrip(), None, ""
    body = text[:match.start()].rstrip()
    date = match[1].strip()
    if not ISO_DATE_RE.fullmatch(date):
        return body, None, date
    try:
        return body, dt.date.fromisoformat(date), ""
    except ValueError:
        return body, None, date


# ---- 待办 ------------------------------------------------------------------


@dataclass(frozen=True)
class Todo:
    line: str
    kind: str  # "", 起始日 or 话题
    value: str
    text: str
    noted: dt.date | None = None

    @property
    def keywords(self) -> list[str]:
        return [item for item in KEYWORD_SPLIT_RE.split(self.value) if item] if self.kind == "话题" else []

    def due(self, today: dt.date) -> bool:
        """Whether the opening brief lists it; 话题 items only come with a matching message."""
        if self.kind == "起始日":
            return dt.date.fromisoformat(self.value) <= today
        return self.kind == ""

    def overdue(self, today: dt.date) -> bool:
        """Whether to ask the user about it: more than TODO_ASK_DAYS past its 起始日, or past when it was noted without one.

        A 话题 item waits for its topic however long that takes, so it never is.
        """
        if self.kind == "话题":
            return False
        dates = [self.noted] if self.noted else []
        if self.kind == "起始日":
            dates.append(dt.date.fromisoformat(self.value))
        return bool(dates) and (today - max(dates)).days > TODO_ASK_DAYS


def parse_todo_line(line: str) -> tuple[Todo | None, str]:
    """One 待办 line, or the reason it is malformed."""
    match = TODO_RE.match(line)
    if not match:
        return None, "待办只能是「- 正文」或「- [条件 值] 正文」的单行列表项"
    kind, value, text = match.group("kind") or "", (match.group("value") or "").strip(), match.group("text")
    if kind and kind not in TODO_KINDS:
        return None, f"条件只能是 {'、'.join(TODO_KINDS)}，不是「{kind}」"
    if kind == "起始日":
        try:
            dt.date.fromisoformat(value)
        except ValueError:
            return None, f"起始日要写成 YYYY-MM-DD，不是「{value}」"
    if kind == "话题" and not KEYWORD_SPLIT_RE.split(value)[0]:
        return None, "话题条件至少要有一个关键词"
    body, noted, _ = _split_stamp(text, NOTED_RE)
    return Todo(line, kind, value, body, noted), ""


def parse_todos(text: str) -> tuple[list[Todo], list[str]]:
    """Every item of a 待办 file, plus `行号：原因` for each line that is not one."""
    todos: list[Todo] = []
    errors: list[str] = []
    lines = text.splitlines()
    first = next((number for number, line in enumerate(lines, 1) if line.strip()), 0)
    seen: dict[str, int] = {}
    for number, line in enumerate(lines, 1):
        if not line.strip() or (number == first and line.startswith("# ")):
            continue
        todo, reason = parse_todo_line(line.rstrip())
        if todo and todo.line in seen:
            # The index keys each item by its line, so a repeat would collide there.
            errors.append(f"第 {number} 行：和第 {seen[todo.line]} 行完全相同，删掉其中一行")
        elif todo:
            seen[todo.line] = number
            todos.append(todo)
        else:
            errors.append(f"第 {number} 行：{reason}")
    return todos, errors


def stamp_todos(text: str, today: dt.date) -> str:
    """Add `（记于 <today>）` to the 待办 lines that have no such note yet."""
    return "".join(
        f"{line.rstrip()}（记于 {today.isoformat()}）\n" if line.startswith("- ") and not NOTED_RE.search(line.rstrip()) else line
        for line in text.splitlines(keepends=True)
    )


# ---- 现状 ------------------------------------------------------------------


@dataclass(frozen=True)
class StateItem:
    section: str  # "## 环境事实", "## 正在做", or "" outside those two sections
    line: str
    text: str
    verified: dt.date | None = None

    def stale(self, today: dt.date) -> bool:
        """Whether this item has reached its review period without being updated or re-confirmed."""
        limit = STATE_SECTION_DAYS.get(self.section)
        return limit is not None and self.verified is not None and (today - self.verified).days >= limit


def _unfenced_lines(lines: list[str]) -> Iterator[tuple[int, str]]:
    """Yield each line outside ``` or ~~~ code fences with its original list index."""
    fence_char = ""
    fence_len = 0
    for index, line in enumerate(lines):
        stripped = line.rstrip()
        if fence_char:
            if stripped.startswith(fence_char * fence_len) and not stripped.lstrip(fence_char):
                fence_char, fence_len = "", 0
            continue
        match = FENCE_RE.match(stripped)
        if match:
            fence_char, fence_len = match.group(1)[0], len(match.group(1))
            continue
        yield index, line


def _state_items(lines: list[str]) -> Iterator[tuple[int, StateItem, str]]:
    section = ""
    for index, raw_line in _unfenced_lines(lines):
        line = raw_line.rstrip()
        if line.strip() in STATE_SECTIONS:
            section = line.strip()
        elif raw_line.startswith("- "):
            body, verified, invalid = _split_stamp(line[2:], VERIFIED_RE)
            yield index, StateItem(section, line, body, verified), invalid


def _line_ending(line: str) -> str:
    if line.endswith("\r\n"):
        return "\r\n"
    return "\n" if line.endswith("\n") else ""


def strip_state_stamp(line: str) -> str:
    """Remove a trailing `（核于 YYYY-MM-DD）` from a bullet line so size checks, diffs and summaries ignore it."""
    if not line.startswith("- "):
        return line
    return VERIFIED_DATE_RE.sub("", line.rstrip()).rstrip() + _line_ending(line)


def strip_state_stamps(text: str) -> str:
    """A 现状 document without its trailing verification dates, leaving fenced code blocks untouched."""
    lines = text.splitlines(keepends=True)
    for index, line in _unfenced_lines(lines):
        lines[index] = strip_state_stamp(line)
    return "".join(lines)


def state_bytes(text: str) -> int:
    """How many UTF-8 bytes a 现状 uses toward STATE_MAX_BYTES; trailing verification dates do not count."""
    return len(strip_state_stamps(text).encode("utf-8"))


def parse_state(text: str, today: dt.date | None = None) -> tuple[list[StateItem], list[str]]:
    """Every `- ` item of a 现状 with its section and verification date, plus `行号：原因` for invalid or future dates."""
    items: list[StateItem] = []
    errors: list[str] = []
    for index, item, invalid in _state_items(text.splitlines()):
        items.append(item)
        if invalid:
            errors.append(f"第 {index + 1} 行：核于日期要写成合法的 YYYY-MM-DD，不是「{invalid}」")
        elif today is not None and item.verified is not None and item.verified > today:
            errors.append(f"第 {index + 1} 行：核于日期不能晚于今天（{today.isoformat()}），不是「{item.verified.isoformat()}」")
    return items, errors


def stamp_state(text: str, previous: str, today: dt.date) -> str:
    """Maintain `（核于 YYYY-MM-DD）` on every 现状 bullet item across edits:

    - New or changed item body -> stamped with `today` (even if an old suffix was left behind).
    - Unchanged body with an explicit valid date -> keeps that date (keeps old date or accepts confirmation).
    - Unchanged body whose suffix was dropped -> inherits the committed date so rewrites cannot silently renew old items.
    """
    prior = {
        (item.section, item.text): item.verified
        for _, item, _ in _state_items(previous.splitlines())
        if item.verified is not None
    }
    lines = text.splitlines(keepends=True)
    for index, item, invalid in _state_items(lines):
        if invalid or not item.text or (item.verified is not None and item.verified > today):
            continue
        previous_date = prior.get((item.section, item.text))
        stamp = (item.verified or previous_date) if previous_date is not None else today
        lines[index] = f"- {item.text}（核于 {stamp.isoformat()}）{_line_ending(lines[index])}"
    return "".join(lines)


# ---- checks ------------------------------------------------------------------


def stray_headings(text: str) -> list[int]:
    """The numbers of the lines after the title that open a section other than the 现状 two; code blocks do not count."""
    return [
        index + 1 for index, line in _unfenced_lines(text.splitlines())
        if index > 0 and re.match(r"#{1,6}\s", line) and line.strip() not in STATE_SECTIONS
    ]


def state_room(text: str) -> str:
    """How much of its size limit a 现状 uses, shown wherever a session reads one so that it writes within the limit."""
    return f"已用 {state_bytes(text)}/{STATE_MAX_BYTES} 字节"


def check_file(rel_path: str, text: str) -> list[str]:
    """Problems a 现状 or 待办 must not have; other files are not checked."""
    name = rel_path.rsplit("/", 1)[-1]
    errors: list[str] = []
    if name in (STATE, TODO) and not text.lstrip().startswith("# "):
        errors.append("第一行要是一级标题")
    if name == STATE:
        size = state_bytes(text)
        if size > STATE_MAX_BYTES:
            errors.append(f"超过 {STATE_MAX_BYTES} 字节（现为 {size}）：删掉已不成立或可现查的内容，新内容替代旧内容")
        errors.extend(f"第 {number} 行：现状只有「环境事实」「正在做」两段，目标、进度、决定和约定都不写" for number in stray_headings(text))
        errors.extend(parse_state(text, today=dt.date.today())[1])
    if name == TODO:
        errors.extend(parse_todos(text)[1])
    return errors


def history_lines(text: str) -> list[int]:
    """The numbers of the 现状 lines that read like what happened, not how things stand."""
    return [number for number, line in enumerate(text.splitlines(), 1) if HISTORY_RE.search(line)]


# ---- Git and files ---------------------------------------------------------------

# The scheduled sync runs under pythonw: without this each console child flashes a window.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def git(*args: str, check: bool = True) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root()), "-c", "core.quotepath=false", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW,
        check=False,
    )
    if check and completed.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {completed.stderr.strip()}")
    return completed.stdout


def uncommitted_paths(*, check: bool = True) -> list[str]:
    """Changed paths in Git status order, with Git's quoting and rename notation."""
    return [line[3:] for line in git("status", "--porcelain", check=check).splitlines() if line.strip()]


def edited_paths(rel_dir: str) -> list[str]:
    """Tracked files under rel_dir whose content differs from HEAD, staged or not."""
    return git("diff", "--name-only", "HEAD", "--", rel_dir).splitlines()


def head_blob(rel_path: str) -> str:
    """The committed blob id of a path, '' when HEAD has no such file."""
    return git("rev-parse", "--verify", "--quiet", f"HEAD:{rel_path}", check=False).strip()


def last_commit_of(rel_path: str) -> str:
    return git("log", "-1", "--format=%h %s", "--", rel_path, check=False).strip()


def commits_of(*rel_paths: str, limit: int | None = None) -> list[tuple[str, int, str]]:
    """Recent (hash, epoch, subject) commits touching any of rel_paths, newest first."""
    if not rel_paths:
        return []
    count = [f"-n{limit}"] if limit is not None else []
    raw_log = git("log", *count, "--format=%H%x00%ct%x00%s", "--", *rel_paths)
    found: list[tuple[str, int, str]] = []
    for line in raw_log.splitlines():
        parts = line.split("\x00", 2)
        if len(parts) == 3 and parts[1].isdigit():
            found.append((parts[0], int(parts[1]), parts[2]))
    return found


def file_at(commit_hash: str, rel_path: str) -> bytes | None:
    """Exact content of rel_path at commit_hash, or None when absent in that commit."""
    if not commit_hash or not git("ls-tree", "--full-tree", commit_hash, "--", rel_path).strip():
        return None
    completed = subprocess.run(
        ["git", "-C", str(root()), "-c", "core.quotepath=false", "show", f"{commit_hash}:{rel_path}"],
        capture_output=True, creationflags=NO_WINDOW, check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"无法读取 {rel_path} 在 {commit_hash[:8]} 的内容")
    return completed.stdout


def committed_at(rel_path: str) -> int | None:
    """When a path was last committed, in epoch seconds."""
    stamp = git("log", "-1", "--format=%ct", "--", rel_path, check=False).strip()
    return int(stamp) if stamp.isdigit() else None


def state_content_committed_at(rel_path: str, limit: int = 20) -> int | None:
    """When a 现状's content (ignoring trailing verification date renewals) last changed, in epoch seconds."""
    history = commits_of(rel_path, limit=limit)
    if not history:
        return None
    def body_at(commit_hash: str) -> str | None:
        raw = file_at(commit_hash, rel_path)
        return None if raw is None else strip_state_stamps(raw.decode("utf-8", errors="replace"))
    latest_body = body_at(history[0][0])
    last_epoch = history[0][1]
    for commit_hash, epoch, _ in history[1:]:
        if body_at(commit_hash) != latest_body:
            break
        last_epoch = epoch
    return last_epoch


def commits_since(directory: str, epoch: int) -> int:
    """How many commits touched a project directory after that moment, 0 when it is in no Git repository."""
    try:
        completed = subprocess.run(
            ["git", "-C", directory, "rev-list", "--count", f"--since={epoch}", "HEAD", "--", "."],
            capture_output=True, text=True, timeout=2, creationflags=NO_WINDOW, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):  # a hook must stay quick whatever that directory is
        return 0
    return int(completed.stdout.strip()) if completed.returncode == 0 and completed.stdout.strip().isdigit() else 0


class WriteConflict(RuntimeError):
    """The working files or Git index changed before a requested write."""


@contextlib.contextmanager
def _git_lock():
    with state.lock("vault-git", timeout=60) as locked:
        if not locked:
            raise TimeoutError("另一个会话正在提交记忆库，请稍后重试")
        yield


def commit(rel_paths: list[str], message: str) -> str:
    """Stage exactly these paths (additions, edits and removals) and commit; '' when nothing changed."""
    if not rel_paths:
        return ""
    with _git_lock():
        return _commit(rel_paths, message)


def commit_edits(updates: dict[str, tuple[bytes | None, bytes | None]], message: str) -> str:
    """Commit expected → desired bytes together, restoring writes on a failed file replacement or commit."""
    if not updates:
        return ""
    rel_paths = list(updates)
    with _git_lock():
        if git("diff", "--cached", "--name-only", "--", *rel_paths).strip():
            raise WriteConflict("目标文件含已暂存的 Git 改动，请先处理再试")
        changed: list[str] = []
        staging = False
        try:
            for rel, (before, after) in updates.items():
                if file_bytes(rel) != before:
                    raise WriteConflict(f"{rel} 在保存前被改过，请刷新后重试")
                if before != after:
                    state.replace_file(root() / rel, after)
                    changed.append(rel)
            staging = True
            return _commit(rel_paths, message)
        except (OSError, RuntimeError) as exc:
            errors: list[str] = []
            for rel in reversed(changed):
                before, after = updates[rel]
                try:
                    if file_bytes(rel) != after:
                        raise WriteConflict(f"{rel} 已被其他程序修改")
                    state.replace_file(root() / rel, before)
                except (OSError, WriteConflict) as restore_error:
                    errors.append(str(restore_error))
            if staging:
                try:
                    git("reset", "-q", "HEAD", "--", *rel_paths)
                except RuntimeError as restore_error:
                    errors.append(str(restore_error))
            if errors:
                raise RuntimeError(f"{exc}\n恢复保存前的状态时失败：{'、'.join(errors)}") from exc
            raise


def _commit(rel_paths: list[str], message: str) -> str:
    git("add", "-A", "--", *rel_paths)
    if not git("diff", "--cached", "--name-only", "--", *rel_paths).strip():
        return ""
    git("commit", "-q", "-m", message, "--", *rel_paths)
    return git("rev-parse", "--short", "HEAD", check=False).strip()


TEMPLATES = config.RUNTIME_ROOT / "templates" / "vault"
RULES = "AGENTS.md"


def create() -> str:
    """Make the configured Vault directory a Vault from the templates, or keep the one there, and bring its
    rules up to this Runtime's: "created", "updated" (rules rewritten) or "current".

    Raises RuntimeError for a directory that holds files but no Vault."""
    directory = root()
    if (directory / TABLE).is_file():
        changed = sync_rules()
        changed = migrate_table() or changed
        return "updated" if changed else "current"
    if directory.exists() and any(directory.iterdir()):
        raise RuntimeError(f"{directory} 里已有别的文件，不是记忆库；请选一个空目录或已有的记忆库")
    for template in TEMPLATES.rglob("*"):
        if template.is_file():
            relative = template.relative_to(TEMPLATES).as_posix()
            target = directory / (".gitignore" if relative == "gitignore" else relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(template.read_bytes())
    if not (directory / ".git").exists():
        git("init", "-q")
    git("config", "core.autocrlf", "false")
    if not git("config", "user.email", check=False).strip():  # a machine without a Git identity still commits
        git("config", "user.name", "记忆统筹")
        git("config", "user.email", "memory@localhost")
    git("add", "-A")
    git("commit", "-q", "-m", "memory: 建立记忆库")
    return "created"


def sync_rules() -> bool:
    """Rewrite the Vault's AGENTS.md to this Runtime's and commit it; whether it changed."""
    wanted = (TEMPLATES / RULES).read_bytes()
    if file_bytes(RULES) == wanted:
        return False
    state.replace_file(root() / RULES, wanted)
    commit([RULES], "memory: 更新记忆规则")
    return True


def to_recycle_bin(path: Path) -> None:
    """Move a file or directory to the Windows recycle bin; raises OSError when the shell refuses."""
    import ctypes
    from ctypes import wintypes

    class FileOperation(ctypes.Structure):  # SHFILEOPSTRUCTW
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                    ("fFlags", wintypes.WORD), ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", wintypes.LPVOID),
                    ("lpszProgressTitle", wintypes.LPCWSTR)]

    delete, allow_undo, no_confirmation, silent, no_error_ui = 3, 0x40, 0x10, 0x4, 0x400
    operation = FileOperation(wFunc=delete, pFrom=str(path.resolve()) + "\0",  # the API wants the list double-null-terminated
                              fFlags=allow_undo | no_confirmation | silent | no_error_ui)
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if code or operation.fAnyOperationsAborted:
        raise OSError(f"无法把 {path} 移进回收站（错误 {code}）")

"""Search index over the Vault: every 现状 and every 待办 item is one unit.

The `units` table is rebuilt from the Markdown on every scan (the Vault is
small); `vectors` keeps one embedding per (model, text hash), for these units and
the raw archive's chunks alike, so only new or changed text costs an embedding.
Search fuses a Chinese-bigram keyword ranking with the vector ranking; without
the embedding API it is keywords only.
"""
from __future__ import annotations

import array
import contextlib
import datetime as dt
import hashlib
import itertools
import math
import re
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass

import memory_config as config
import memory_models as models
import memory_state as state
import memory_transcripts as sources
import memory_vault as vault

RRF_K = 5
QUERY_CHARS = 500
POINTER_MIN_CHARS = 12  # non-blank characters; shorter replies ("按你建议来") carry no topic
POINTER_MIN_CANDIDATES = 3
POINTER_TITLE_CHARS = 80  # of a chunk's opening, which the score's bonus reads
POINTER_PASSAGE_CHARS = 80  # of the chunk, shown with the pointer
POINTER_PASSAGE_GAIN = 2  # shared words a later window needs over the opening to replace it; one more is chance
CONTINUED = "（接）"  # opens a chunk that repeats its turn's question ahead of a later window
# A request takes about 0.3 s.  Every message pays this when the API hangs, and only loses its pointers when it gives up.
HOOK_EMBED_TIMEOUT = 1.5


@dataclass(frozen=True)
class Unit:
    rel_path: str
    part: str
    project_id: str
    kind: str
    title: str
    text: str

    @property
    def sha(self) -> str:
        return text_sha(self.title, self.text)


def text_sha(title: str, text: str) -> str:
    """What a vector is stored under: a hash of what was embedded."""
    return hashlib.sha256(f"{title}\n{text}".encode()).hexdigest()


def carries_topic(prompt: str) -> bool:
    return len("".join(prompt.split())) >= POINTER_MIN_CHARS


def split_title(text: str) -> tuple[str, str]:
    lines = text.strip().splitlines()
    if lines and lines[0].startswith("# "):
        return lines[0][2:].strip(), "\n".join(lines[1:]).strip()
    return "", text.strip()


def vault_units() -> list[Unit]:
    units: list[Unit] = []
    for project in vault.all_projects():
        state_text = vault.read(project.rel(vault.STATE))
        if state_text.strip():
            title, body = split_title(state_text)
            units.append(Unit(project.rel(vault.STATE), "", project.project_id, "现状", title, vault.strip_state_stamps(body)))
        todos, _ = vault.parse_todos(vault.read(project.rel(vault.TODO)))
        for todo in todos:
            part = hashlib.sha256(todo.line.encode("utf-8")).hexdigest()[:12]
            units.append(Unit(project.rel(vault.TODO), part, project.project_id, "待办", todo.text, todo.line))
    return units


def scan(conn: sqlite3.Connection) -> int:
    """Swap all units for the Vault's current ones, then drop vectors nothing uses."""
    units = vault_units()
    with conn:
        conn.execute("DELETE FROM units")
        conn.executemany(
            "INSERT INTO units VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(u.rel_path, u.part, u.project_id, u.kind, u.title, u.text, u.sha) for u in units],
        )
        prune_vectors(conn)
        if models.provider("embedding") != "off":  # turning embeddings off must not cost the vectors
            conn.execute("DELETE FROM vectors WHERE model != ?", (models.vector_model(),))
    return len(units)


def prune_vectors(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM vectors WHERE sha NOT IN (SELECT sha FROM units UNION SELECT sha FROM raw_chunks)")


def pack(vector: list[float]) -> bytes:
    return array.array("f", vector).tobytes()


def unpack(blob: bytes) -> array.array:
    values = array.array("f")
    values.frombytes(blob)
    return values


def sync_vectors(conn: sqlite3.Connection, budget_seconds: float | None = 60.0, *, raw: bool = False) -> str:
    """Embed units, with `raw` then raw chunks, without a vector; 'synced', 'partial' or 'unavailable'.

    Only what searches the raw archive or runs in the background takes `raw`: its backlog must not slow a save.
    """
    model = models.vector_model()
    pending = conn.execute(
        "SELECT DISTINCT u.sha, u.title, u.text FROM units u LEFT JOIN vectors v ON v.model=? AND v.sha=u.sha WHERE v.sha IS NULL",
        (model,),
    ).fetchall()
    if raw:
        pending += conn.execute(
            "SELECT DISTINCT c.sha, '' AS title, c.text FROM raw_chunks c LEFT JOIN vectors v ON v.model=? AND v.sha=c.sha WHERE v.sha IS NULL",
            (model,),
        ).fetchall()
    deadline = None if budget_seconds is None else time.monotonic() + budget_seconds
    rejected = 0
    for offset in range(0, len(pending), models.BATCH):
        if deadline is not None and time.monotonic() >= deadline:
            return "partial"
        batch = pending[offset : offset + models.BATCH]
        try:
            embedded = embed_rows(batch, deadline)
        except models.ModelUnavailable as exc:
            if offset:
                return "partial"
            state.set_setting(conn, "vectors:error", exc.reason)  # for the alert after failing rounds
            return "unavailable"
        rejected += len(batch) - len(embedded)
        with conn:
            conn.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)", [(model, row["sha"], pack(v)) for row, v in embedded])
    return "partial" if rejected else "synced"


def embed_rows(batch: list[sqlite3.Row], deadline: float | None) -> list[tuple[sqlite3.Row, list[float]]]:
    """The rows with their vectors.  A text the API refuses must not hold up the others: it is left out and tried again next time."""
    def text(row: sqlite3.Row) -> str:
        return f"{row['title']}\n{row['text']}"

    def remaining() -> float:
        return 60 if deadline is None else min(60, deadline - time.monotonic())

    timeout = remaining()
    if timeout <= 0:
        return []
    try:
        return list(zip(batch, models.embed([text(row) for row in batch], timeout)))
    except models.ModelRejected:
        pass
    embedded = []
    for row in batch:
        timeout = remaining()
        if timeout <= 0:
            break
        try:
            embedded.append((row, models.embed([text(row)], timeout)[0]))
        except models.ModelRejected as exc:
            state.log("index", {"rejected": row["sha"], "error": str(exc)[:300]})
    return embedded


def refresh(conn: sqlite3.Connection, budget_seconds: float | None = 60.0, *, raw: bool = False) -> str:
    scan(conn)
    return sync_vectors(conn, budget_seconds, raw=raw)


# ---- ranking ------------------------------------------------------------------


def tokens(text: str) -> set[str]:
    found = set(re.findall(r"[a-z0-9_.+-]{2,}", text.lower()))
    for run in re.findall(r"[㐀-鿿]{2,}", text):
        found.update(run[index : index + 2] for index in range(len(run) - 1))
    return found


def coverage(query: str, text: str) -> float:
    wanted = tokens(query)
    return len(wanted & tokens(text)) / len(wanted) if wanted else 0.0


query_vectors: dict[tuple[str, str], list[float] | models.ModelUnavailable] = {}


def query_vector(query: str, timeout: float) -> list[float]:
    """The query's embedding, once per process and model, a failure too: one hook asks for it more than once;
    raises ModelUnavailable."""
    key = (models.vector_model(), query)
    if key not in query_vectors:
        try:
            query_vectors[key] = models.embed([query[:QUERY_CHARS]], timeout=timeout, query=True)[0]
        except models.ModelUnavailable as exc:
            query_vectors[key] = exc
    found = query_vectors[key]
    if isinstance(found, models.ModelUnavailable):
        raise found
    return found


def similarities(conn: sqlite3.Connection, query: str, rows: list[sqlite3.Row], timeout: float) -> dict[tuple[str, str], float]:
    """Cosine of the query with every row that has a vector; raises ModelUnavailable."""
    model = models.vector_model()
    shas = list({row["sha"] for row in rows})
    stored: dict[str, array.array] = {}
    for start in range(0, len(shas), 500):
        chunk = shas[start : start + 500]
        marks = ",".join("?" for _ in chunk)
        stored.update(
            (row["sha"], unpack(row["vector"]))
            for row in conn.execute(f"SELECT sha, vector FROM vectors WHERE model=? AND sha IN ({marks})", (model, *chunk))
        )
    if not stored:
        return {}
    wanted = query_vector(query, timeout)
    return {
        (row["rel_path"], row["part"]): math.sumprod(wanted, stored[row["sha"]])
        for row in rows
        if row["sha"] in stored
    }


CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
NUM = r"(\d{1,4}|[一二两三四五六七八九十]{1,3})"
WEEK = r"(?:周|星期|礼拜)"


def number(text: str) -> int:
    """Arabic or Chinese numerals up to 九十九."""
    if text.isdigit():
        return int(text)
    if "十" not in text:
        return CN_DIGITS.get(text, 0)
    tens, _, ones = text.partition("十")
    return CN_DIGITS.get(tens, 1 if not tens else 0) * 10 + CN_DIGITS.get(ones, 0)


def month_span(year: int, month: int) -> tuple[dt.date, dt.date]:
    first = dt.date(year, month, 1)
    return first, (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)


def time_window(query: str, today: dt.date | None = None) -> tuple[dt.date, dt.date] | None:
    """The date range the first time expression in the query names (inclusive), or None.

    Dates without a year are taken as the latest such date not after today.
    """
    today = today or dt.date.today()
    monday = today - dt.timedelta(days=today.weekday())

    def day(match: re.Match) -> tuple[dt.date, dt.date]:
        year, month, mday = match.group(1), number(match.group(2)), number(match.group(3))
        date = dt.date(int(year) if year else today.year, month, mday)
        if not year and date > today:
            date = date.replace(year=date.year - 1)
        return date, date

    def month(match: re.Match) -> tuple[dt.date, dt.date]:
        year, value = match.group(1), number(match.group(2))
        start, end = month_span(int(year) if year else today.year, value)
        return month_span(start.year - 1, value) if not year and start > today else (start, end)

    def weekday(match: re.Match) -> tuple[dt.date, dt.date]:
        week = monday - dt.timedelta(weeks=1 if match.group(1) else 0)
        date = week + dt.timedelta(days=WEEKDAYS[match.group(2)])
        if not match.group(1) and date > today:
            date -= dt.timedelta(weeks=1)
        return date, date

    def back(days: int) -> tuple[dt.date, dt.date]:
        """The last `days` days, today included."""
        return today - dt.timedelta(days=days - 1), today

    def ago(days: int) -> tuple[dt.date, dt.date]:
        return today - dt.timedelta(days=days), today - dt.timedelta(days=days)

    last_month = month_span(*(today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12))
    rules = [
        (r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", day),
        (rf"(?:(\d{{4}})年)?{NUM}月{NUM}[日号]?", day),
        (rf"(?:(\d{{4}})年)?{NUM}月(?!份?以[来后])", month),
        (r"大前天", lambda m: ago(3)),
        (r"前天", lambda m: ago(2)),
        (r"昨天|昨日|昨晚", lambda m: ago(1)),
        (r"今天|今日|今晚", lambda m: ago(0)),
        (rf"(?:最近|近|过去|这){NUM}天", lambda m: back(number(m.group(1)))),
        (rf"(?:最近|近|过去){NUM}个?{WEEK}", lambda m: back(7 * number(m.group(1)))),
        (rf"(?:最近|近|过去){NUM}个月", lambda m: back(30 * number(m.group(1)))),
        (rf"{NUM}天前", lambda m: ago(number(m.group(1)))),
        (r"最近几天|这几天|前几天", lambda m: back(3)),
        (rf"(上个?)?{WEEK}([一二三四五六天]|日(?!志))", weekday),
        (rf"上上个?{WEEK}", lambda m: (monday - dt.timedelta(weeks=2), monday - dt.timedelta(days=8))),
        (rf"上个?{WEEK}", lambda m: (monday - dt.timedelta(weeks=1), monday - dt.timedelta(days=1))),
        (rf"(?:本|这个?){WEEK}", lambda m: (monday, today)),
        (r"上个?月", lambda m: last_month),
        (r"(?:本|这个?)月", lambda m: (today.replace(day=1), today)),
    ]
    found = []
    for order, (pattern, span) in enumerate(rules):
        if match := re.search(pattern, query):
            with contextlib.suppress(ValueError):
                start, end = span(match)
                found.append((match.start(), order, start, min(end, today)))
    return min(found)[2:] if found else None


def fuse(rankings: list[list]) -> list:
    """One order from several rankings, by reciprocal rank."""
    fused: dict = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, 1):
            fused[key] = fused.get(key, 0.0) + 1.0 / (RRF_K + rank)
    return sorted(fused, key=lambda key: -fused[key])


def search(conn: sqlite3.Connection, query: str, *, project_id: str = "", limit: int = 5) -> tuple[list[sqlite3.Row], bool]:
    """The best 现状 and 待办 units for a query, and whether vectors took part."""
    rows = conn.execute("SELECT * FROM units WHERE ? = '' OR project_id = ?", (project_id, project_id)).fetchall()
    keyed = {(row["rel_path"], row["part"]): row for row in rows}
    keyword = {key: 3 * coverage(query, row["title"]) + coverage(query, row["text"]) for key, row in keyed.items()}
    rankings = [[key for key, score in sorted(keyword.items(), key=lambda item: -item[1]) if score > 0]]
    semantic = False
    try:
        sims = similarities(conn, query, rows, timeout=5)
        if sims:
            rankings.append(sorted(sims, key=lambda key: -sims[key]))
            semantic = True
    except models.ModelUnavailable:
        pass
    return [keyed[key] for key in fuse(rankings)[:limit]], semantic


def close_todo_lines(conn: sqlite3.Connection, prompt: str, *, project_id: str) -> set[str]:
    """The 待办 lines of this project a message means without using their keywords; raises ModelUnavailable."""
    threshold = float(config.section("pointers")["topic_similarity"])
    if not carries_topic(prompt):
        return set()
    rows = conn.execute("SELECT * FROM units WHERE project_id=? AND kind='待办'", (project_id,)).fetchall()
    sims = similarities(conn, prompt, rows, timeout=HOOK_EMBED_TIMEOUT)
    return {row["text"] for row in rows if sims.get((row["rel_path"], row["part"]), 0.0) >= threshold}


def pointer_candidates(conn: sqlite3.Connection, project_id: str) -> list[sqlite3.Row]:
    """What a message of this project may point at: its archived chunks, keyed by session."""
    # Sub-agents and delegated tasks are not what the user talked about; the sessions that started them report back.
    rows = conn.execute(
        """SELECT c.session AS rel_path, c.id AS part, substr(c.text, 1, ?) AS title, c.sha, c.day, f.cwd
           FROM raw_chunks c JOIN raw_files f ON f.session=c.session WHERE f.project_id=? AND f.role IN (?, ?)""",
        (POINTER_TITLE_CHARS, project_id, *sources.CONVERSATION_ROLES)).fetchall()
    excluded = vault.excluded_directories()
    if not excluded:
        return rows
    allowed = {cwd for cwd in {row["cwd"] for row in rows} if not vault.excluded(cwd, excluded)}
    return [row for row in rows if row["cwd"] in allowed]


@dataclass(frozen=True)
class Pointer:
    """An archived session a message is close to, with the passage of it to show."""

    session: str
    day: str
    passage: str


# A link runs to the first blank, closing bracket, quote or non-ASCII character (Chinese prose follows one without a
# blank); a Windows path in quotes may hold blanks, a bare one ends at the first.
ADDRESS_RE = re.compile(
    r"""https?://([^/\s?#)\]>"'\x80-\U0010ffff]+)[^\s)\]>"'\x80-\U0010ffff]*"""
    r"""|(?<=")[A-Za-z]:[\\/](?:[^\\/"\n]+[\\/])+([^\\/"\n]+)(?=")"""
    r"""|[A-Za-z]:[\\/](?:[^\\/\s"]+[\\/])+([^\\/\s"]+)""")


def short_address(match: re.Match) -> str:
    """A link as its site, a Windows path as its file name."""
    site, *names = match.groups()
    return f"{site}/…" if site else next(name for name in names if name)


def passage(chunk: str, prompt: str) -> str:
    """The stretch of a chunk to show with a pointer: the window sharing the most words with the message.

    A chunk opens with its turn's question, which often tells nothing of what the turn was about
    (attached files, a fixed handover phrase, a wrapper the host added).  A later window replaces
    the opening only when it shares clearly more with the message; it starts at a clause that
    shares a word itself, the earliest of the best.  Links and paths are cut to their site and
    file name first: the rest of an address fills the line and tells nothing.
    """
    chunk = ADDRESS_RE.sub(short_address, chunk.removeprefix(CONTINUED))
    # A run of dots or dashes is a token too, and ruled lines and tables are full of them.
    wanted = {token for token in tokens(ADDRESS_RE.sub(short_address, prompt[:QUERY_CHARS])) if any(map(str.isalnum, token))}

    def shared(start: int, end: int) -> int:
        return len(wanted & tokens(chunk[start:end]))

    bounds = [0, *(match.end() for match in re.finditer(r"(?:[。！？；，\n]|[!?;,](?=\s))\s*", chunk)), len(chunk)]
    start, most = 0, shared(0, POINTER_PASSAGE_CHARS) + POINTER_PASSAGE_GAIN - 1
    for at, end in itertools.pairwise(bounds):
        reach = shared(at, at + POINTER_PASSAGE_CHARS)
        if reach > most and shared(at, end):
            start, most = at, reach
    return " ".join(chunk[start : start + POINTER_PASSAGE_CHARS].split())


# Shares of real prompts that got a pointer, and a 话题 待办 by meaning, when the thresholds were set by hand on real
# prompts (智谱 embedding-3: threshold 3.1, topic_similarity 0.7).  Calibrating another model matches these shares.
POINTER_SHARE = 0.25
TOPIC_SHARE = 0.0225  # replaying 400 archived prompts against 智谱 at 0.7
CALIBRATION_PROMPTS = 400
CALIBRATION_MINIMUM = 50
PROMPT_END_RE = re.compile(r"\n(?:助手|命令|报错|改动)：")


def replay_prompts(conn: sqlite3.Connection, limit: int = CALIBRATION_PROMPTS) -> list[tuple[str, str, str]]:
    """Real user prompts from the archive, newest first, with their session and project; old summaries are not prompts."""
    rows = conn.execute(
        """SELECT c.text, c.session, f.project_id FROM raw_chunks c JOIN raw_files f ON f.session=c.session
           WHERE c.text LIKE '用户：%' AND c.session NOT LIKE 'legacy:%' AND f.role IN (?, ?)
           ORDER BY c.day DESC, c.id DESC LIMIT ?""", (*sources.CONVERSATION_ROLES, limit * 3))
    prompts, seen = [], set()
    for text, session, project in rows:
        prompt = PROMPT_END_RE.split(text[3:], 1)[0].strip()
        if carries_topic(prompt) and prompt not in seen:
            seen.add(prompt)
            prompts.append((prompt, session, project))
            if len(prompts) == limit:
                break
    return prompts[:limit]


def calibrate(conn: sqlite3.Connection) -> dict:
    """Pointer threshold and topic_similarity for the current embedding model, from replayed real prompts: the values
    at which the same shares of prompts get a pointer and a 话题 待办 as under the hand-set ones.

    A prompt's own session, and every session that holds the same words, is left out of what it may point at.
    Raises ValueError when the archive holds too few prompts, ModelUnavailable when the model does not answer."""
    prompts = replay_prompts(conn)
    if len(prompts) < CALIBRATION_MINIMUM:
        raise ValueError(f"存档里能用来校准的提问只有 {len(prompts)} 条，至少要 {CALIBRATION_MINIMUM} 条；先用默认值，用一阵再校准")
    models.embed(["校准"], timeout=60, query=True)  # a cold local model loads before the replay's short timeouts
    best, topical = [], []
    todos = defaultdict(list)
    for row in conn.execute("SELECT project_id, rel_path, part, sha FROM units WHERE kind='待办'"):
        todos[row["project_id"]].append(row)
    for prompt, session, project in prompts:
        query_vector(prompt, timeout=30)
        holders = {row[0] for row in conn.execute("SELECT DISTINCT session FROM raw_chunks WHERE instr(text, ?) > 0", (prompt[:200],))}
        _, score = pointers(conn, prompt, project_id=project, exclude=holders | {session})
        best.append(score if score is not None else -math.inf)
        rows = todos.get(project)
        sims = similarities(conn, prompt, rows, timeout=30) if rows else {}
        topical.append(max(sims.values(), default=-1.0))

    def at_share(values: list[float], share: float) -> float:
        ranked = sorted(values, reverse=True)
        return ranked[max(0, min(len(ranked) - 1, round(share * len(ranked)) - 1))]

    threshold = at_share(best, POINTER_SHARE)
    if not math.isfinite(threshold):
        raise ValueError("回放的提问几乎都没有可比的存档片段，没法校准")
    result = {"threshold": round(threshold, 2), "prompts": len(prompts)}
    if any(value > -1.0 for value in topical):
        result["topic_similarity"] = round(at_share(topical, TOPIC_SHARE), 3)
    return result


def pointers(conn: sqlite3.Connection, prompt: str, *, project_id: str, exclude: set[str]) -> tuple[list[Pointer], float | None]:
    """The sessions of this project the message is unusually close to, and the best score.

    Raw cosine is not comparable across messages, so a candidate's score is its
    similarity in standard deviations above the project's other candidates
    (leaving the candidate itself out, so the score is not capped by their
    number), plus a bonus for the share of its opening the message mentions.  A
    message too short to carry a topic of its own gets none.  Raises
    ModelUnavailable when the API cannot be reached.
    """
    settings = config.section("pointers")
    if not settings["enabled"] or not carries_topic(prompt):
        return [], None
    rows = pointer_candidates(conn, project_id)
    if len(rows) < POINTER_MIN_CANDIDATES:  # too few to tell what is unusually close, so no need to ask the API
        return [], None
    sims = similarities(conn, prompt, rows, timeout=HOOK_EMBED_TIMEOUT)
    if len(sims) < POINTER_MIN_CANDIDATES:
        return [], None
    by_key = {(row["rel_path"], row["part"]): row for row in rows}
    # Mean and spread of the others from the totals, minus the candidate itself.
    count, total, squares = len(sims) - 1, math.fsum(sims.values()), math.fsum(value * value for value in sims.values())
    scores = {}
    for key, value in sims.items():
        if key[0] in exclude:
            continue
        mean = (total - value) / count
        spread = max(math.sqrt(max((squares - value * value) / count - mean * mean, 0.0)), float(settings["min_spread"]))
        scores[key] = (value - mean) / spread + float(settings["title_weight"]) * coverage(by_key[key]["title"], prompt)
    ranked = sorted(scores, key=lambda key: -scores[key])
    chosen: dict[str, sqlite3.Row] = {}
    for key in ranked:
        if scores[key] < float(settings["threshold"]) or len(chosen) == int(settings["max_pointers"]):
            break
        if by_key[key]["sha"] not in {row["sha"] for row in chosen.values()}:  # a forked session repeats the text
            chosen.setdefault(key[0], by_key[key])
    found = []
    for row in chosen.values():
        # A refresh can delete or replace the ranked chunk while the hook runs.
        match = conn.execute("SELECT text FROM raw_chunks WHERE id=? AND session=? AND sha=?",
                             (row["part"], row["rel_path"], row["sha"])).fetchone()
        if match is not None:
            found.append(Pointer(row["rel_path"], row["day"], passage(match["text"], prompt)))
    return found, (round(scores[ranked[0]], 2) if ranked else None)

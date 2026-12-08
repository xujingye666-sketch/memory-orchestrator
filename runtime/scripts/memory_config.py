"""Runtime configuration: where the Vault, the state and the hosts live, and tunable values.

Everything comes from the Runtime's `config/agent-memory.toml`
(`AGENT_MEMORY_CONFIG` points elsewhere, which is how the tests run against a
temporary Vault).  A missing section means its defaults.  Setup and the desktop write the file through
`update`, so it holds plain values only: comments do not survive a write.
"""
from __future__ import annotations

import contextlib
import os
import tempfile
import time
import tomllib
from collections.abc import Generator
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

RUNTIME_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path("config") / "agent-memory.toml"


class Host(NamedTuple):
    name: str
    # Each host sets its own variable in the shells its session starts, so a host started from
    # another host's shell never takes that session for its own.
    session_variable: str


# The AI tools memory can be wired to, by the name they act under (--actor), in the order setup lists them.
HOSTS = {
    "claude": Host("Claude Code", "CLAUDE_CODE_SESSION_ID"),
    "codex": Host("Codex", "CODEX_THREAD_ID"),
    "antigravity": Host("Antigravity", "ANTIGRAVITY_CONVERSATION_ID"),
    "dsh": Host("DeepSeek Harness", "DSH_SESSION_ID"),
}

DEFAULTS: dict[str, dict[str, Any]] = {
    # Stop asks for one memory write once the context grew this much since the
    # opening context or the session's last write or nudge.
    "nudge": {"enabled": True, "context_growth_tokens": 150000},
    # Embeddings for search, pointers and 话题 待办.  provider "local" runs the bundled model (memory_local),
    # "api" an OpenAI-compatible API at url, "off" searches by keywords only.  A config without provider
    # predates local models: its url and key make it "api".  dimensions 0 sends no size: the model's own,
    # for APIs that refuse the field.  query_prefix goes before a query, not a stored text (instruction-tuned models).
    "embedding": {"provider": "", "url": "", "api_key": "", "model": "", "dimensions": 0, "query_prefix": ""},
    # UserPromptSubmit pointers at what the project's sessions said: similarity standardized
    # over the project's other candidates plus the share of a title the message
    # mentions.  The threshold was set on real prompts; hooks.jsonl keeps each
    # prompt's best score ("best") for setting it again.  min_spread floors the
    # spread (real projects show about 0.04), which a project with a handful of
    # candidates can otherwise make tiny enough to inflate every score.  topic_similarity
    # is the cosine at which a message brings up a 话题 待办 without its keywords.
    # All of these belong to the embedding model; set them again after changing it.  These are for
    # 智谱 embedding-3 at 1024: the threshold gives a pointer to as many real prompts as bge-m3 did
    # at 3.5 (about a quarter), and topic_similarity is what was set on real prompts for this model before.
    "pointers": {"enabled": True, "threshold": 3.1, "title_weight": 1.0, "min_spread": 0.03, "max_pointers": 3, "topic_similarity": 0.7},
    # Reranking of raw archive search: provider as for embedding; an API takes POST url with model, query,
    # documents and top_n and answers results with index.  Off, search keeps its fused order.
    "rerank": {"provider": "", "url": "", "api_key": "", "model": "", "timeout_seconds": 20},
    # The bundled llama.cpp server for provider "local": its port and key are set by setup; device is the
    # llama.cpp device it runs on ("Vulkan0", "none" for the CPU), chosen by `memoryctl models probe`.
    "local": {"port": 0, "api_key": "", "device": "auto", "idle_seconds": 600},
    # APIs go through the system proxy unless this is false; local models never do.
    "network": {"system_proxy": True},
    # Regular expressions cut from the start of every message before it is searched or pointed at, for words that
    # open every reply or request and tell nothing (a sign-off a user asked their AI for, say).  The archive keeps them.
    "archive": {"strip_patterns": []},
}


def config_file() -> Path:
    explicit = os.environ.get("AGENT_MEMORY_CONFIG", "").strip()
    return Path(explicit) if explicit else RUNTIME_ROOT / CONFIG_PATH


def use(path: Path) -> None:
    """Read the config at path from now on in this process: setup works on a Runtime home other than its own."""
    os.environ["AGENT_MEMORY_CONFIG"] = str(path)
    load.cache_clear()


def exists() -> bool:
    return config_file().is_file()


@contextlib.contextmanager
def file_lock(path: Path, timeout: float = 30.0) -> Generator[bool]:
    """An exclusive lock on the file at path across processes; yields False when it could not be taken in time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        deadline = time.monotonic() + timeout
        locked = False
        while not locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
        try:
            yield locked
        finally:
            if locked and os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def update(changes: dict[str, Any]) -> None:
    """Merge changes into the config file and write it: a dict value updates that section, None drops a key.

    Processes that update at once each read the others' changes first, so none is lost."""
    path = config_file()
    with file_lock(path.with_name(path.name + ".lock")) as locked:
        if not locked:
            raise RuntimeError(f"{path} 正被别的进程修改，请稍后重试")
        current = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        for key, value in changes.items():
            if isinstance(value, dict):
                section = dict(current.get(key) or {})
                section.update(value)
                current[key] = {k: v for k, v in section.items() if v is not None}
            elif value is None:
                current.pop(key, None)
            else:
                current[key] = value
        with tempfile.NamedTemporaryFile("w", dir=path.parent, suffix=".tmp", delete=False, encoding="utf-8", newline="\n") as scratch:
            scratch.write(dump(current))
        os.replace(scratch.name, path)
    load.cache_clear()


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    if isinstance(value, list):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    raise TypeError(f"config cannot hold {type(value).__name__}")


def dump(values: dict[str, Any]) -> str:
    """TOML for plain values, lists of them and one level of sections."""
    lines = [f"{key} = {_value(value)}" for key, value in values.items() if not isinstance(value, dict)]
    for key, value in values.items():
        if isinstance(value, dict):
            lines += ["", f"[{key}]", *(f"{name} = {_value(item)}" for name, item in value.items())]
    return "\n".join(lines).lstrip("\n") + "\n"


@lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    path = config_file()
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError:
        raise SystemExit(f"agent memory config is missing: {path}")


def section(name: str) -> dict[str, Any]:
    values = dict(DEFAULTS[name])
    configured = load().get(name)
    if isinstance(configured, dict):
        values.update({key: value for key, value in configured.items() if key in values})
    return values


def _path[Default: Path | None](key: str, default: Default) -> Path | Default:
    """A configured path, or its default if the config leaves it out."""
    value = str((load() if exists() else {}).get(key) or "").strip()
    return Path(os.path.expandvars(value)).expanduser() if value else default


def hosts() -> list[str]:
    """The hosts setup wires to memory; a config from before the choice existed meant every installed one."""
    chosen = load().get("hosts")
    return list(chosen) if isinstance(chosen, list) else list(HOSTS)


def home() -> Path:
    """The Runtime home whose config this is; setup reads it from another Runtime's scripts."""
    return config_file().parent.parent


def vault_root() -> Path:
    return _path("memory_root", home() / "vault")


def state_root() -> Path:
    """Holds state.sqlite, logs/, locks/, archive/ and models/; the Runtime home unless configured."""
    return _path("state_root", home())


def backup_root() -> Path | None:
    """Where the scheduled run keeps the one daily package of the Vault, the raw archive and the state; None for no backup."""
    return _path("backup_root", None)


def claude_home() -> Path:
    return _path("claude_home", Path.home() / ".claude")


def codex_home() -> Path:
    return _path("codex_home", Path.home() / ".codex")


def dsh_home() -> Path:
    return _path("dsh_home", Path.home() / ".dsh")


def antigravity_home() -> Path:
    """Antigravity 2.0's data directory (the IDE and the CLI keep theirs beside it under other names)."""
    return _path("antigravity_home", Path.home() / ".gemini" / "antigravity")


def antigravity_config() -> Path:
    """Antigravity's user-level customization root, where it finds skills/ and hooks.json."""
    return _path("antigravity_config", antigravity_home().parent / "config")


def dsh_profile() -> str:
    """The DSH profile that carries the hook bridge: the desktop app's own."""
    return str(load().get("dsh_profile") or "desktop")


def dsh_app() -> Path:
    """Where the DSH desktop app is installed."""
    return _path("dsh_app", Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "DeepSeek Harness")


def memoryctl() -> Path:
    return RUNTIME_ROOT / "memoryctl.cmd"

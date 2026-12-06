"""The bundled local models: which ones there are, where their files come from, the server that runs them, and how
fast this machine runs them.

Model files live in <state root>/models and are checked against their SHA-256 when downloaded.  One llama.cpp
server in router mode answers both kinds by alias ("embedding", "rerank"): it loads a model on its first request
and unloads it after `[local] idle_seconds` without one, so an idle machine keeps only the small router.  The server
listens on 127.0.0.1 behind a key of its own, which setup writes to the config with the port.
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import json
import math
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import memory_config as config
import memory_state as state


class LocalUnavailable(RuntimeError):
    """The local server cannot answer: its program or model file is missing, or it did not come up in time."""


QWEN_QUERY = "Instruct: Given a search query, retrieve relevant passages from past conversation records that answer the query\nQuery:"


@dataclass(frozen=True)
class Model:
    id: str
    kind: str  # "embedding" or "rerank"
    name: str
    file: str
    size: int
    sha256: str
    urls: tuple[str, ...]  # tried in order; the first is the fastest in mainland China
    license: str
    pooling: str = ""
    query_prefix: str = ""
    # Pointer settings calibrated for this embedding model on real prompts (memoryctl retrieval calibrate).
    pointers: dict = field(default_factory=dict)


def _sources(modelscope: str, huggingface: str, file: str, revision: str = "main") -> tuple[str, ...]:
    urls = [f"https://www.modelscope.cn/models/{modelscope}/resolve/master/{file}"] if modelscope else []
    return (*urls, f"https://hf-mirror.com/{huggingface}/resolve/{revision}/{file}",
            f"https://huggingface.co/{huggingface}/resolve/{revision}/{file}")


CATALOG: dict[str, Model] = {model.id: model for model in (
    Model("qwen3-embedding-0.6b", "embedding", "Qwen3-Embedding-0.6B", "Qwen3-Embedding-0.6B-Q8_0.gguf", 639150592,
          "06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439",
          _sources("Qwen/Qwen3-Embedding-0.6B-GGUF", "Qwen/Qwen3-Embedding-0.6B-GGUF", "Qwen3-Embedding-0.6B-Q8_0.gguf"),
          "Apache-2.0", pooling="last", query_prefix=QWEN_QUERY, pointers={"threshold": 3.82, "topic_similarity": 0.579}),
    Model("yuanbao-reranker-0.6b", "rerank", "Yuanbao-Reranker-0.6B", "Yuanbao-Reranker-0.6B-Q8_0.gguf", 639155136,
          "4c051aa4d4ea7276fdbef78b1a97869929b241f9812ffffdeeff35b431473912",
          _sources("xjy2006105/Yuanbao-Reranker-0.6B-GGUF", "ai-babai/Yuanbao-Reranker-0.6B-GGUF", "Yuanbao-Reranker-0.6B-Q8_0.gguf", "v0.1.1"), "Apache-2.0"),
    Model("bge-reranker-v2-m3", "rerank", "bge-reranker-v2-m3", "bge-reranker-v2-m3-Q8_0.gguf", 635676416,
          "a43c7c9b11a4c1517e5bf95151960e1621d1b72f7a493364b01e386cf1aaa1d3",
          _sources("gpustack/bge-reranker-v2-m3-GGUF", "gpustack/bge-reranker-v2-m3-GGUF", "bge-reranker-v2-m3-Q8_0.gguf"),
          "Apache-2.0"),
)}
DEFAULTS = {"embedding": "qwen3-embedding-0.6b", "rerank": "yuanbao-reranker-0.6b"}
# Reranking 30 candidates slower than this makes search feel stuck; setup leaves local reranking off then.
RERANK_SECONDS_LIMIT = 3.0
DOWNLOAD_PARTS = 8
START_SECONDS = 15
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB: outlive the hook whose job object started the server
# Below normal, which the model processes it starts inherit: indexing in the background must not slow a game.
BELOW_NORMAL = 0x00004000
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def models_dir() -> Path:
    return config.state_root() / "models"


def server_program() -> Path:
    return config.RUNTIME_ROOT / "llama" / "llama-server.exe"


def model_path(model: Model) -> Path:
    return models_dir() / model.file


def installed(model: Model) -> bool:
    path = model_path(model)
    return path.is_file() and path.stat().st_size == model.size


# ---- downloads ----

def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener() if config.section("network")["system_proxy"] else DIRECT


def download(model: Model, progress: Callable[[int, int], None] = lambda done, total: None) -> None:
    """Fetch the model file from the first source that serves it intact; raises OSError when none does."""
    if installed(model):
        progress(model.size, model.size)
        return
    models_dir().mkdir(parents=True, exist_ok=True)
    failures = []
    for url in model.urls:
        try:
            _fetch(url, model, progress)
            return
        except (OSError, ValueError) as exc:
            failures.append(f"{url.split('/')[2]}：{exc}")
    raise OSError(f"下载 {model.name} 失败（{'；'.join(failures)}）")


def _fetch(url: str, model: Model, progress: Callable[[int, int], None]) -> None:
    opener = _opener()
    target = model_path(model)
    step = -(-model.size // DOWNLOAD_PARTS)
    ranges = [(start, min(start + step, model.size) - 1) for start in range(0, model.size, step)]
    parts = [target.with_name(f"{model.file}.part{index}") for index in range(len(ranges))]
    lock = threading.Lock()
    done = sum(part.stat().st_size for part in parts if part.exists())

    def fetch_range(index: int) -> None:
        nonlocal done
        start, end = ranges[index]
        part = parts[index]
        complete = lambda: start + (part.stat().st_size if part.exists() else 0) > end
        error: Exception | str = "连接提前结束"
        for _attempt in range(5):
            if complete():
                return
            have = part.stat().st_size if part.exists() else 0
            request = urllib.request.Request(url, headers={"Range": f"bytes={start + have}-{end}", "User-Agent": "memory-orchestrator"})
            try:
                with opener.open(request, timeout=30) as response, part.open("ab") as handle:
                    if response.status != 206:
                        raise ValueError("服务器不支持分段下载")
                    while chunk := response.read(1 << 20):
                        handle.write(chunk)
                        with lock:
                            done += len(chunk)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                error = exc
        if not complete():
            raise OSError(f"多次重试仍断开：{error}")

    with concurrent.futures.ThreadPoolExecutor(len(ranges)) as pool:
        futures = [pool.submit(fetch_range, index) for index in range(len(ranges))]
        while not all(future.done() for future in futures):
            progress(done, model.size)
            time.sleep(0.5)
        for future in futures:
            future.result()
    progress(done, model.size)
    digest = hashlib.sha256()
    temporary = target.with_name(model.file + ".tmp")
    with temporary.open("wb") as out:
        for part in parts:
            with part.open("rb") as handle:
                while chunk := handle.read(1 << 22):
                    digest.update(chunk)
                    out.write(chunk)
    for part in parts:
        part.unlink()
    if digest.hexdigest() != model.sha256:
        temporary.unlink()
        raise ValueError("文件校验不符，已丢弃")
    os.replace(temporary, target)


# ---- the server ----

def _settings() -> dict:
    """Port and key, chosen once and kept in the config."""
    local = config.section("local")
    if not (local["port"] and local["api_key"]):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        config.update({"local": {"port": port, "api_key": secrets.token_urlsafe(24)}})
        local = config.section("local")
    return local


def _request(path: str, body: dict | None, timeout: float) -> dict:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    local = _settings()
    request = urllib.request.Request(f"http://127.0.0.1:{local['port']}{path}", data=data, headers={
        "Authorization": f"Bearer {local['api_key']}", "Content-Type": "application/json"})
    with DIRECT.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def running() -> bool:
    try:
        _request("/v1/models", None, 0.5)  # does not wake a sleeping model
        return True
    except (OSError, ValueError):
        return False


def _presets() -> Path:
    """The router's model presets: the chosen model of each kind whose file is in place."""
    chosen = {kind: config.section(kind) for kind in ("embedding", "rerank")}
    lines = ["version = 1", "", "[*]", "cache-ram = 0", "parallel = 1", "c = 4096", "ub = 4096", "b = 4096"]
    device = config.section("local")["device"]
    if device == "none":
        lines += ["device = none", "n-gpu-layers = 0"]
    else:  # every layer on the GPU; one device, or llama.cpp splits a model across a GPU and the integrated one
        lines += ["n-gpu-layers = 99"] + ([f"device = {device}"] if device != "auto" else [])
    for kind, section in chosen.items():
        model = CATALOG.get(section["model"]) if section["provider"] == "local" else None
        if not model or model.kind != kind or not installed(model):
            continue
        lines += ["", f"[{kind}]", f"model = {model_path(model).as_posix()}"]
        lines += ["embeddings = true", f"pooling = {model.pooling}"] if kind == "embedding" else ["reranking = true"]
    path = models_dir() / "presets.ini"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _pid_file() -> Path:
    return models_dir() / "server.pid"


def start(wait: float = START_SECONDS) -> None:
    """Start the server unless it answers; wait up to `wait` seconds for it.  Raises LocalUnavailable."""
    if running():
        return
    program = server_program()
    if not program.is_file():
        raise LocalUnavailable(f"缺少本地模型程序 {program}，请在记忆统筹里修复安装")
    deadline = time.monotonic() + wait
    with state.lock("local-server", timeout=wait) as locked:
        if not locked or running():
            return _wait(deadline)
        local = _settings()
        log = config.state_root() / "logs" / "local-server.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        command = [str(program), "--models-preset", str(_presets()), "--models-max", "2", "--no-webui",
                   "--sleep-idle-seconds", str(int(local["idle_seconds"])), "--host", "127.0.0.1",
                   "--port", str(local["port"]), "--api-key", local["api_key"], "--log-file", str(log)]
        options = {"cwd": str(program.parent), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                   "stderr": subprocess.DEVNULL, "close_fds": True}
        try:
            child = subprocess.Popen(command, creationflags=NO_WINDOW | NEW_GROUP | BELOW_NORMAL | BREAKAWAY, **options)
        except OSError:  # a job that forbids breaking away
            child = subprocess.Popen(command, creationflags=NO_WINDOW | NEW_GROUP | BELOW_NORMAL, **options)
        _pid_file().write_text(str(child.pid), encoding="utf-8")
        _wait(deadline)


def _wait(deadline: float) -> None:
    while time.monotonic() < deadline:
        if running():
            return
        time.sleep(0.1)
    raise LocalUnavailable("本地模型服务没有按时启动")


def stop() -> None:
    """Stop the server and its model processes, if this Runtime started them."""
    path = _pid_file()
    with contextlib.suppress(OSError, ValueError):
        pid = int(path.read_text(encoding="utf-8"))
        # A server that died left its pid behind, and Windows may have given that number to another program.
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                                encoding="mbcs", errors="replace", creationflags=NO_WINDOW, check=False).stdout
        if server_program().name.lower() in listed.lower():
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW, check=False)
        path.unlink()
    deadline = time.monotonic() + 5
    while running() and time.monotonic() < deadline:
        time.sleep(0.1)


def restart() -> None:
    """Apply a changed model choice or device: the router reads its presets at start."""
    stop()
    start()


def warm() -> None:
    """Load the embedding model in the background, so a session's first message does not wait for it."""
    script = Path(__file__).with_name("memoryctl.py")
    with contextlib.suppress(OSError):
        subprocess.Popen([sys.executable, "-X", "utf8", str(script), "models", "warm"], creationflags=NO_WINDOW | NEW_GROUP | BREAKAWAY,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def embed(texts: list[str], timeout: float) -> list[list[float]]:
    start(wait=timeout)
    answer = _request("/v1/embeddings", {"model": "embedding", "input": texts}, timeout)
    return [row["embedding"] for row in sorted(answer["data"], key=lambda row: int(row["index"]))]


def rerank(query: str, documents: list[str], limit: int, timeout: float) -> list[int]:
    start(wait=timeout)
    answer = _request("/v1/rerank", {"model": "rerank", "query": query, "documents": documents, "top_n": limit}, timeout)
    return [int(row["index"]) for row in answer["results"]][:limit]


# ---- how fast this machine is ----

SAMPLE = ("记忆系统把每个会话清洗后存进原始存档，检索时同时按关键词和意思查找，再由重排模型给候选排序。" * 14)[:800]
RERANK_CANDIDATES = 30  # what one search hands the reranker


def devices() -> dict[str, str]:
    """llama.cpp's devices on this machine by id ("Vulkan0": its name), the CPU as "none"."""
    program = server_program()
    if not program.is_file():
        raise LocalUnavailable(f"缺少本地模型程序 {program}，请在记忆统筹里修复安装")
    listed = subprocess.run([str(program), "--list-devices"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                            creationflags=NO_WINDOW, timeout=60, check=False).stdout
    found = dict(re.findall(r"(?m)^\s+(\w+\d+): (.+?) \(", listed))
    return {**found, "none": "CPU"}


def probe() -> dict:
    """Time the embedding model on every device of this machine and keep the fastest that computes sound vectors.

    Reranking a search's candidates is timed as embedding as many: the models are the same size, and the reranker may
    not be downloaded yet.  The chosen device goes into the config; the server is left stopped and starts on it at the
    next request."""
    previous = config.section("embedding")
    model = CATALOG.get(previous["model"]) if previous["provider"] == "local" else None
    model = model or CATALOG[DEFAULTS["embedding"]]
    if not installed(model):
        raise LocalUnavailable(f"{model.name} 还没下载")
    config.update({"embedding": {"provider": "local", "model": model.id}})
    tried, failed = [], []
    documents = [f"{index} {SAMPLE}" for index in range(RERANK_CANDIDATES)]

    def timed(action) -> tuple[float, list]:
        began = time.monotonic()
        result = action()
        return time.monotonic() - began, result

    try:
        for device, name in devices().items():
            config.update({"local": {"device": device}})
            try:
                restart()
                embed(["预热"], 180)  # a GPU's first run may compile its shaders
                query_seconds, (first, second, again) = timed(
                    lambda: embed(["网卡为什么被禁用了", "上周把向量模型换成了哪个", "网卡为什么被禁用了"], 60))
                seconds, _ = timed(lambda: embed(documents, 180))
                if seconds < 2 * RERANK_SECONDS_LIMIT:  # the first full batch still warms a GPU up; time it once more
                    seconds = min(seconds, timed(lambda: embed(documents, 180))[0])
            except (OSError, ValueError, KeyError, LocalUnavailable) as exc:
                failed.append({"device": device, "name": name, "error": str(exc)[:300]})
                continue
            tried.append({"device": device, "name": name, "query_ms": round(query_seconds * 1000 / 3),
                          "rerank_seconds": round(seconds, 1), "vectors_ok": _sane(first, second, again)})
    finally:
        stop()
        config.update({"embedding": {key: previous[key] for key in ("provider", "model")}})
    sound = [entry for entry in tried if entry["vectors_ok"]]
    if not sound:
        config.update({"local": {"device": "auto"}})
        detail = "；".join(f"{entry['name']}：{entry['error']}" for entry in failed)
        raise LocalUnavailable("这台电脑上的本地向量模型算不出正确结果" + (f"（{detail}）" if detail else ""))
    best = min(sound, key=lambda entry: entry["rerank_seconds"])
    config.update({"local": {"device": best["device"]}})
    return {**best, "rerank_ok": best["rerank_seconds"] <= RERANK_SECONDS_LIMIT, "tried": tried, "failed": failed}


def _sane(first: list[float], second: list[float], again: list[float]) -> bool:
    def cosine(a, b):
        return math.sumprod(a, b) / ((math.sqrt(math.sumprod(a, a)) * math.sqrt(math.sumprod(b, b))) or 1)

    finite = all(math.isfinite(value) for value in (*first, *second))
    return finite and cosine(first, again) > 0.999 and cosine(first, second) < 0.98

"""Embeddings and reranking, from the bundled local models or an API, as the Runtime config chooses.

Both are optional: provider "off", a missing model or key, a failed connection, a timeout or a malformed answer
raises `ModelUnavailable` and the caller goes on without them.  One request is one attempt; nothing here waits
or retries, except that a local server that is not running yet gets the request's own timeout to come up.
"""
from __future__ import annotations

import contextlib
import http.client
import json
import math
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import memory_config as config
import memory_local as local


class ModelUnavailable(RuntimeError):
    """`reason` tells the user, in the opening brief's words, what went wrong and so what to fix."""

    def __init__(self, detail: str, reason: str = "接口回的内容看不懂") -> None:
        super().__init__(detail)
        self.reason = reason


class ModelRejected(ModelUnavailable):
    """The API refuses this input (too long, filtered, malformed); other input may still pass."""


BATCH = 64
# Well inside the 3072 tokens one input may have, however the text splits into tokens.
MAX_TEXT_CHARS = 2500
REJECTED = (400, 413, 422)
# Providers do not agree on a status for an empty account (硅基流动 402, 智谱 429 as for rate limits),
# so its words in the answer decide.
BALANCE_WORDS = ("余额", "欠费", "充值", "balance", "arrear")
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SYSTEM_PROXY = urllib.request.build_opener()


def provider(kind: str) -> str:
    """"local", "api" or "off" for "embedding" or "rerank"; a config from before providers had url and key only."""
    return _provider(config.section(kind))


def _provider(section: dict) -> str:
    if section["provider"] in ("local", "api", "off"):
        return section["provider"]
    return "api" if section["url"] and section["api_key"] else "off"


def http_reason(status: int, detail: str) -> str:
    try:
        answer = json.loads(detail)
        message = answer.get("message") or answer["error"]["message"]
    except (ValueError, KeyError, TypeError, AttributeError):
        message = detail
    if status == 402 or any(word in detail.lower() for word in BALANCE_WORDS):
        cause = "余额不足"
    elif status in (401, 403):
        cause = "Key 无效或没有权限"
    elif status == 429:
        cause = "请求太频繁被限流"
    elif status >= 500:
        cause = "服务方出错"
    else:
        cause = "接口报错"
    message = " ".join(str(message).split())[:100]
    return f"{cause}（HTTP {status}{'：' + message if message else ''}）"


def vector_model_of(section: dict) -> str:
    """What vectors of this embedding choice are labelled with: vectors of another model or size are not comparable."""
    return f"{section['model']}:{section['dimensions']}"


def vector_model() -> str:
    return vector_model_of(config.section("embedding"))


def post(api: dict, body: dict, timeout: float) -> dict:
    request = urllib.request.Request(
        str(api["url"]),
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api['api_key']}", "Content-Type": "application/json"},
    )
    opener = SYSTEM_PROXY if config.section("network")["system_proxy"] else DIRECT
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        with contextlib.suppress(OSError, http.client.HTTPException):
            detail = exc.read().decode("utf-8", "replace")[:300]
        kind = ModelRejected if exc.code in REJECTED else ModelUnavailable
        raise kind(f"HTTP {exc.code}: {detail}", http_reason(exc.code, detail)) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise ModelUnavailable(f"{type(exc).__name__}: {exc}", "网络不通或超时") from exc
    except ValueError as exc:
        raise ModelUnavailable(f"{type(exc).__name__}: {exc}") from exc


@contextlib.contextmanager
def _local_errors():
    try:
        yield
    except local.LocalUnavailable as exc:
        raise ModelUnavailable(str(exc), str(exc)) from exc
    except urllib.error.HTTPError as exc:
        kind = ModelRejected if exc.code in REJECTED else ModelUnavailable
        raise kind(f"local HTTP {exc.code}", f"本地模型出错（HTTP {exc.code}）") from exc
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        raise ModelUnavailable(f"local {type(exc).__name__}: {exc}", "本地模型没有响应") from exc


def unit(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


def embed(texts: list[str], timeout: float, *, query: bool = False) -> list[list[float]]:
    """Unit-length embeddings of `texts`, in order; `query` marks search text, which some models want prefixed."""
    api = config.section("embedding")
    chosen = _provider(api)
    if chosen == "off" or (chosen == "api" and not (api["url"] and api["api_key"])):
        raise ModelUnavailable("not configured")
    model = local.CATALOG.get(api["model"]) if chosen == "local" else None
    if chosen == "local" and not model:
        raise ModelUnavailable(f"unknown local model {api['model']}", "本地向量模型没选好，请在记忆统筹里重新选择")
    prefix = (model.query_prefix if model else api["query_prefix"]) if query else ""
    vectors: list[list[float]] = []
    for start in range(0, len(texts), BATCH):
        batch = [prefix + text[:MAX_TEXT_CHARS] for text in texts[start : start + BATCH]]
        if model:
            with _local_errors():
                vectors.extend(unit([float(value) for value in row]) for row in local.embed(batch, timeout))
            continue
        body = {"model": api["model"], "input": batch}
        if api["dimensions"]:  # some APIs refuse the field for a model of one fixed size
            body["dimensions"] = int(api["dimensions"])
        answer = post(api, body, timeout)
        try:
            rows = sorted(answer["data"], key=lambda row: int(row["index"]))
            vectors.extend(unit([float(value) for value in row["embedding"]]) for row in rows)
        except (ValueError, KeyError, TypeError) as exc:
            raise ModelUnavailable(f"{type(exc).__name__}: {exc}") from exc
    if len(vectors) != len(texts):
        raise ModelUnavailable("embedding count mismatch")
    return vectors


# Cloud services offered in the desktop's settings.  pointers are the thresholds set on real prompts for that model;
# a model without them needs `memoryctl retrieval calibrate` after enough sessions are archived.
PRESETS: tuple[dict[str, Any], ...] = (
    {"id": "zhipu", "name": "智谱", "embedding": {"url": "https://open.bigmodel.cn/api/paas/v4/embeddings", "model": "embedding-3",
                                                "dimensions": 1024, "pointers": {"threshold": 3.1, "topic_similarity": 0.7}}},
    {"id": "siliconflow", "name": "硅基流动",
     "embedding": {"url": "https://api.siliconflow.cn/v1/embeddings", "model": "Qwen/Qwen3-Embedding-0.6B", "dimensions": 0,
                   "query_prefix": local.QWEN_QUERY, "pointers": local.CATALOG["qwen3-embedding-0.6b"].pointers},
     "rerank": {"url": "https://api.siliconflow.cn/v1/rerank", "model": "Qwen/Qwen3-Reranker-4B"}},
)


def settings() -> dict:
    """What the desktop shows: each kind's provider and model (never a key), the local models and the presets."""
    shown = {}
    for kind in ("embedding", "rerank"):
        section = config.section(kind)
        shown[kind] = {"provider": _provider(section), "model": section["model"], "url": section["url"],
                       "has_key": bool(section["api_key"]), "dimensions": section.get("dimensions", 0), "query_prefix": section.get("query_prefix", "")}
    shown["local"] = {"device": config.section("local")["device"], "running": local.running(),
                      "defaults": local.DEFAULTS, "rerank_seconds_limit": local.RERANK_SECONDS_LIMIT,
                      "models": [{"id": m.id, "kind": m.kind, "name": m.name, "size": m.size, "license": m.license, "installed": local.installed(m)}
                                 for m in local.CATALOG.values()]}
    shown["presets"] = list(PRESETS)
    pointers = config.section("pointers")
    shown["pointers"] = {key: pointers[key] for key in ("threshold", "topic_similarity")}
    return shown


def known_pointers(section: dict) -> dict:
    """The thresholds set for this embedding choice, {} for a model nobody calibrated."""
    if section.get("provider") == "local":
        model = local.CATALOG.get(section.get("model", ""))
        return dict(model.pointers) if model else {}
    for preset in PRESETS:
        api = preset.get("embedding") or {}
        if api.get("url") == section.get("url") and api.get("model") == section.get("model"):
            return dict(api.get("pointers") or {})
    return {}


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url.strip()).netloc.lower()


def configure(changes: dict) -> dict:
    """Apply the desktop's choice of models: {"embedding": {...}, "rerank": {...}}.

    A section without api_key keeps the stored key, for the same service only.  A new embedding model brings its calibrated thresholds, or
    reports that it needs calibrating; a changed local choice restarts the local server.  Returns settings()."""
    before = {kind: config.section(kind) for kind in ("embedding", "rerank")} | {"device": config.section("local")["device"]}
    update: dict = {}
    for kind in ("embedding", "rerank"):
        wanted = changes.get(kind)
        if not wanted:
            continue
        if wanted.get("provider") not in ("local", "api", "off"):
            raise ValueError(f"{kind} 的 provider 只能是 local、api 或 off")
        if wanted["provider"] == "local" and (wanted.get("model") not in local.CATALOG or local.CATALOG[wanted["model"]].kind != kind):
            raise ValueError(f"没有这个本地模型：{wanted.get('model')}")
        if wanted["provider"] == "api" and not wanted.get("api_key") and _host(wanted.get("url", "")) != _host(before[kind]["url"]):
            raise ValueError("换了服务就要重新填 API Key：原来的 Key 不会发给新的服务")
        fields = {"provider", "url", "api_key", "model"}
        fields |= {"dimensions", "query_prefix"} if kind == "embedding" else {"timeout_seconds"}
        update[kind] = {key: value for key, value in wanted.items() if key in fields}
    if update:
        config.update(update)
    after = {kind: config.section(kind) for kind in ("embedding", "rerank")} | {"device": config.section("local")["device"]}
    embedding = after["embedding"]
    needs_calibration = False
    if vector_model_of(before["embedding"]) != vector_model_of(embedding) and _provider(embedding) != "off":
        thresholds = known_pointers(embedding)
        if thresholds:
            config.update({"pointers": thresholds})
        needs_calibration = not thresholds
    if before != after and local.running():
        local.stop()  # the next request starts it with the new presets
    return {**settings(), "needs_calibration": needs_calibration}


def rerank(query: str, documents: list[str], limit: int) -> list[int] | None:
    """The positions of the best `limit` documents, best first; None when reranking is off.

    Raises ModelUnavailable when the call fails.
    """
    api = config.section("rerank")
    chosen = _provider(api)
    if chosen == "off" or (chosen == "api" and not (api["url"] and api["api_key"])):
        return None
    if chosen == "local":
        with _local_errors():
            ranks = local.rerank(query, documents, limit, float(api["timeout_seconds"]))
    else:
        answer = post(api, {"model": api["model"], "query": query, "documents": documents, "top_n": limit}, int(api["timeout_seconds"]))
        try:
            ranks = [int(row["index"]) for row in answer["results"]][:limit]
        except (ValueError, KeyError, TypeError) as exc:
            raise ModelUnavailable(f"{type(exc).__name__}: {exc}") from exc
    if not all(0 <= rank < len(documents) for rank in ranks):
        raise ModelUnavailable(f"index outside the {len(documents)} documents")
    return ranks

"""Shared helpers for pipeline job scripts (stdlib only).

The runner executes each script with a JSON payload on stdin
{job, note, config, provider, es}; scripts answer JSON on stdout
and exit 0 success / 1 permanent / 2 retry. Scripts live in jobs/,
so `import _lib` resolves to this file.

Note writes always use partial _update with retry_on_conflict=3:
phase-2 jobs run in parallel over the same note, and a 409 there is
a benign merge race (unlike the jobs board, where 409 is the claim signal).

Black box protocol: new boxes open with the English marker; the Spanish
one marks historical boxes and stays readable forever. Readers use the
marker lists, writers use the English constants.
"""

import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone

BLACKBOX_OPEN = "=== KAIROS BLACK BOX ==="
BLACKBOX_OPEN_MARKERS = ("=== KAIROS BLACK BOX ===", "=== CAJA NEGRA KAIRÓS ===")
BLACKBOX_CLOSE = "=== END ==="
BLACKBOX_CLOSE_MARKERS = ("=== END ===", "=== FIN ===")


class Permanent(Exception):
    """Retry will not help: bad payload, missing prompt, unmapped write."""


class Transient(Exception):
    """Retry may help: ES briefly down, shard birth window, 502/503/504."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _request(url, body, timeout):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        if exc.code in (400, 404):
            raise Permanent(f"HTTP {exc.code} at {url}: {detail}") from exc
        raise Transient(f"HTTP {exc.code} at {url}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise Transient(f"{url} unreachable: {exc}") from exc


# ---- Elasticsearch -----------------------------------------------------

def es_update(es: dict, note_id: str, doc: dict) -> None:
    """Partial update: deep-merges into the note without touching other fields."""
    base = (es.get("url") or "http://localhost:9200").rstrip("/")
    index = es.get("notes_index") or "kairos-notes"
    _request(f"{base}/{index}/_update/{note_id}?retry_on_conflict=3",
             {"doc": doc}, timeout=30)


def es_index(es: dict, index: str, doc_id: str, doc: dict) -> None:
    """Deterministic _id: indexing overwrites (re-runs are idempotent)."""
    base = (es.get("url") or "http://localhost:9200").rstrip("/")
    _request(f"{base}/{index}/_doc/{doc_id}", doc, timeout=30)


def es_delete_by_query(es: dict, index: str, field: str, value: str) -> None:
    base = (es.get("url") or "http://localhost:9200").rstrip("/")
    _request(f"{base}/{index}/_delete_by_query?refresh=true",
             {"query": {"term": {field: value}}}, timeout=60)


def es_search(es: dict, index: str, body: dict):
    """Returns parsed hits, or None only while ES is briefly unavailable
    (502/503/504: shard birth window, overload). A missing index is NOT
    tolerated: the startup checkup materializes the work indexes, so a
    404 after boot is a real bug and surfaces as a retryable error with
    the code visible in the message."""
    base = (es.get("url") or "http://localhost:9200").rstrip("/")
    req = urllib.request.Request(
        f"{base}/{index}/_search", data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (502, 503, 504):
            return None
        raise Transient(f"search HTTP {exc.code}: {exc.read()[:300]}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise Transient(f"search unreachable: {exc}") from exc


# ---- Inference provider -------------------------------------------------

def _chat_body(provider: dict, messages: list, max_tokens: int,
               reasoning_effort: str, response_format: dict = None) -> dict:
    base = (provider.get("base_url") or "").rstrip("/")
    if not base:
        raise Permanent("provider base_url not configured")
    body = {
        # Per-job model (the worker injects the resolved one); the global
        # chat model is the fallback.
        "model": provider.get("model") or provider["chat_model"],
        "messages": messages,
        "max_tokens": max_tokens,
        "reasoning_effort": reasoning_effort,
    }
    if response_format is not None:
        body["response_format"] = response_format
    return base, body


def _chat_content(base: str, body: dict, timeout: int) -> str:
    resp = _request(f"{base}/chat/completions", body, timeout=timeout)
    choice = (resp.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content")
    if content is None:
        finish = choice.get("finish_reason")
        # max_tokens covers reasoning: the model can spend it all thinking.
        raise Permanent(f"chat returned no content (finish_reason={finish}): "
                       f"raise max_tokens in the job config")
    return content


def chat_json(provider: dict, prompt: str, schema: dict,
              max_tokens: int = 2000, name: str = "result",
              reasoning_effort: str = "medium") -> dict:
    """Chat call with response_format json_schema; lenient parse."""
    messages = [{"role": "user", "content": prompt}]
    fmt = {"type": "json_schema",
           "json_schema": {"name": name, "strict": True, "schema": schema}}
    base, body = _chat_body(provider, messages, max_tokens, reasoning_effort, fmt)
    text = _chat_content(base, body, timeout=120).strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n?|\n?```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise Transient(f"unparseable chat json: {exc}; raw head: {text[:200]}")
    # Lenient: unwrap {"key": [...]}, wrap a bare dict when an array is due.
    if isinstance(parsed, dict) and len(parsed) == 1:
        inner = next(iter(parsed.values()))
        if isinstance(inner, list) and schema.get("type") == "object":
            key = next(iter(schema.get("properties", {})))
            parsed = {key: inner}
    if schema.get("type") == "array" and isinstance(parsed, dict):
        parsed = [parsed]
    return parsed


def chat_text(provider: dict, system: str, user: str,
              max_tokens: int = 2000, reasoning_effort: str = "medium",
              timeout: int = 120) -> str:
    """Chat call returning raw content: for long-form text outputs where JSON
    wrapping would only add escaping risk (the black box uses this)."""
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": user})
    base, body = _chat_body(provider, messages, max_tokens, reasoning_effort)
    return _chat_content(base, body, timeout=timeout)


def gliner_extract(provider: dict, text: str, entity_types: list,
                   threshold=None, timeout: int = 60) -> list:
    """Zero-shot NER through the local GLiNER service."""
    url = provider.get("gliner_url")
    if not url:
        raise Permanent("gliner url not configured (pipeline.yaml gliner.url)")
    body = {"text": text, "entity_types": entity_types}
    if threshold is not None:
        body["threshold"] = threshold
    resp = _request(f"{url.rstrip('/')}/extract", body, timeout=timeout)
    return resp.get("entities") or []


def like_matches(text: str, pattern: str) -> bool:
    """SQL-LIKE: % is any run, _ is one char. Anchored both ends."""
    expr = "".join(
        ".*" if ch == "%" else "." if ch == "_" else re.escape(ch)
        for ch in pattern)
    return re.fullmatch(expr, text, re.DOTALL) is not None
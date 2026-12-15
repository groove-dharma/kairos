#!/usr/bin/env python3
"""blackbox: compacts an AI conversation into its recovery record (black
box) and writes it as the note's revised content.

The conversation's black box IS its revision: embedding downstream reads it.
New boxes carry the English protocol markers; the CONTENT is generated
primarily in the language of the conversation being compacted (the prompt
enforces it). Boxes written with the historical Spanish markers stay
readable forever: readers use the marker lists in _lib. Queued as a
standalone job: by the worker for boxed doc types, and directly by the
automation that watches chat history.

Fail-closed: a box that does not validate (exact opening marker, closing
marker) is never written; nothing is left half-done.
"""

import json
import sys

import _lib

OPEN = _lib.BLACKBOX_OPEN
CLOSE = _lib.BLACKBOX_CLOSE


def _normalize(box: str) -> str:
    """Force the English markers even if the model imitated the Spanish
    ones from the conversation being compacted, then repair a missing
    opening or closing line."""
    box = box.strip()
    for marker in _lib.BLACKBOX_OPEN_MARKERS[1:]:
        box = box.replace(marker, OPEN)
    stripped = box.rstrip()
    if stripped.endswith("=== FIN ==="):
        stripped = stripped[: -len("=== FIN ===")].rstrip()
        box = stripped + "\n" + CLOSE
    if not box.startswith(OPEN):
        box = f"{OPEN}\n{box}"
    if not box.rstrip().endswith(CLOSE):
        box = f"{box.rstrip()}\n{CLOSE}\n"
    return box


def _unwrap_json(box: str) -> str:
    """Some models wrap the whole box in a single-key JSON object (a habit
    borrowed from the JSON-returning jobs) even when asked for plain
    text. When the content between the markers parses as a JSON object
    with exactly one string value, that string is the real box."""
    stripped = box.strip()
    if not stripped.startswith(OPEN) or not stripped.rstrip().endswith(CLOSE):
        return box
    inner = stripped[len(OPEN):].strip()
    if inner.endswith(CLOSE):
        inner = inner[: -len(CLOSE)].strip()
    try:
        parsed = json.loads(inner)
    except (json.JSONDecodeError, ValueError):
        return box
    if isinstance(parsed, dict) and len(parsed) == 1:
        value = next(iter(parsed.values()))
        if isinstance(value, str) and value.strip():
            return f"{OPEN}\n{value.strip()}\n{CLOSE}\n"
    return box


def build(payload: dict):
    """Does the work; returns (exit_code, result_dict)."""
    job = payload.get("job") or {}
    note = payload.get("note") or {}
    cfg = payload.get("config") or {}
    es = payload.get("es") or {}
    provider = payload.get("provider") or {}
    note_id = job.get("note_id")

    prompt = cfg.get("prompt")
    if not prompt:
        return 1, {"error": "blackbox prompt not configured "
                            "(jobs.blackbox.prompt in the cascade map)"}

    original = note.get("original") or ""
    if not original.strip():
        return 1, {"error": "conversation note has no original"}
    if len(original) > int(cfg.get("max_input_chars", 100000)):
        return 1, {"error": f"conversation too long for single-pass "
                            f"compaction in v1 ({len(original)} chars)"}

    title = note.get("title") or "(untitled)"
    date = (note.get("created_at") or "")[:10] or "(no date)"
    # Task sandwich: the material is long; a closing line restates the task
    # so it does not get buried at the far end of the context.
    material = (f"# {title}\nfecha: {date}\n\n{original}\n\n---\n"
                "Produce now the recovery record for this conversation.")

    try:
        box = _lib.chat_text(
            provider, system=prompt, user=material,
            max_tokens=int(cfg.get("max_tokens", 32768)),
            reasoning_effort=cfg.get("reasoning_effort", "high"),
            timeout=int(cfg.get("call_timeout", 570)))
        box = _unwrap_json(_normalize(box))
        if not box.startswith(OPEN) or not box.rstrip().endswith(CLOSE):
            # Fail-closed: a box that still does not validate is never written.
            return 1, {"error": "box failed marker validation after normalize"}
        _lib.es_update(es, note_id, {"revised": box,
                                      "updated_at": _lib.now_iso()})
    except _lib.Permanent as exc:
        return 1, {"error": str(exc)}
    except _lib.Transient as exc:
        return 2, {"error": str(exc)}

    return 0, {"ok": True, "box_len": len(box), "source_chars": len(original),
               "markers": "en",
               "model": provider.get("model") or provider.get("chat_model")}


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
    except Exception as exc:
        print(f"invalid json payload: {exc}", file=sys.stderr)
        return 1
    job = payload.get("job") or {}
    code, result = build(payload)
    result = {"job_type": job.get("job_type"),
              "note_id": job.get("note_id"), **result}
    if code != 0:
        # The board's last_error is built from stderr; inline results are
        # discarded on failure, so the error must also travel this way.
        print(result.get("error") or "blackbox failed", file=sys.stderr)
    print(json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
#!/usr/bin/env python3
"""concepts: hierarchical tags from a GLiNER prior plus one chat pass.

GLiNER (tier 0) proposes entities over the note preview; the chat prompt
turns them plus the note into 8-15 hierarchical tags (dimension/value).
Under the target, one reinforced second pass. Tags REPLACE the whole set
on every run (idempotent). The prompt comes from the cascade map
(jobs.concepts.prompt); while it is null, the job fails permanently.
"""

import json
import sys

import _lib

SCHEMA = {
    "type": "object",
    "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
    "required": ["tags"],
    "additionalProperties": False,
}


def _clean(tags: list, max_len: int) -> list:
    out = []
    for t in tags:
        t = str(t).strip().lower()
        if t and len(t) <= max_len and t not in out:
            out.append(t)
    return out


def main() -> int:
    payload = json.loads(sys.stdin.read())
    job = payload.get("job") or {}
    note = payload.get("note") or {}
    cfg = payload.get("config") or {}
    es = payload.get("es") or {}
    provider = payload.get("provider") or {}
    note_id = job.get("note_id")

    prompt = cfg.get("prompt")
    if not prompt:
        print("concepts prompt not configured (jobs.concepts.prompt in "
              "the cascade map)", file=sys.stderr)
        return 1

    revised = note.get("revised") or ""
    text = (revised if revised.strip() else note.get("original") or "")
    text = text[: int(cfg.get("max_chars", 8000))]
    target = int(cfg.get("target", 8))
    max_len = int(cfg.get("tag_max", 100))
    effort = cfg.get("reasoning_effort", "medium")
    max_tokens = int(cfg.get("max_tokens", 1500))

    provenance = "chat"
    try:
        entities = _lib.gliner_extract(provider, text,
                                       cfg.get("entity_types") or [], timeout=60)
        provenance = "gliner+chat"
    except _lib.Permanent as exc:
        print(f"gliner tier-0 unavailable, chat only: {exc}", file=sys.stderr)
        entities = []

    hints = ", ".join(sorted({e.get("text", "") for e in entities
                               if e.get("text")}))
    base_prompt = f"{prompt}\n\n--- NOTE ---\n{text}"
    if hints:
        base_prompt += f"\n\n--- ENTITIES ALREADY DETECTED (use as hints) ---\n{hints}"

    try:
        out = _lib.chat_json(provider, base_prompt, SCHEMA,
                            max_tokens=max_tokens, name="tags",
                            reasoning_effort=effort)
        tags = _clean(out.get("tags") or [], max_len)
        if len(tags) < target and cfg.get("retry_under_target", True) and tags:
            second = _lib.chat_json(
                provider,
                f"{prompt}\n\n--- NOTE ---\n{text}\n\nThe previous list was "
                f"too short: {tags}. Extend it to at least {target} tags, "
                f"keeping the same format.",
                SCHEMA, max_tokens=max_tokens, name="tags",
                reasoning_effort=effort)
            tags = list(dict.fromkeys(tags + _clean(second.get("tags") or [],
                                                    max_len)))
            provenance += "+retry"
        if not tags:
            raise _lib.Permanent("no tags returned")
        _lib.es_update(es, note_id, {"tags": tags,
                                     "updated_at": _lib.now_iso()})
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except _lib.Transient as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                      "ok": True, "count": len(tags),
                      "gliner_entities": len(entities),
                      "provenance": provenance}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
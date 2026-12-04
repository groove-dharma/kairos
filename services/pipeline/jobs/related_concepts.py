#!/usr/bin/env python3
"""related_concepts: proposes related edges between the note's leaf concepts.

A tag is a leaf when no other tag of the note extends it ("domain/x" is a
parent of "domain/x/y"). Under the configured minimum of leaves the job
skips cleanly. Edges are validated against the note's own tags, deduplicated
symmetrically, and stored in metadata.related_edges (kept, not indexed:
they are data for the concept graph when it exists, not a graph themselves).
The prompt comes from the cascade map (jobs.related_concepts.prompt).
"""

import json
import sys

import _lib

SCHEMA = {
    "type": "object",
    "properties": {"edges": {"type": "array", "items": {
        "type": "object",
        "properties": {"from": {"type": "string"}, "to": {"type": "string"}},
        "required": ["from", "to"], "additionalProperties": False}}},
    "required": ["edges"],
    "additionalProperties": False,
}


def main() -> int:
    payload = json.loads(sys.stdin.read())
    job = payload.get("job") or {}
    note = payload.get("note") or {}
    cfg = payload.get("config") or {}
    es = payload.get("es") or {}
    provider = payload.get("provider") or {}
    note_id = job.get("note_id")

    tags = [t for t in (note.get("tags") or []) if t]
    leaves = [t for t in tags
              if not any(o != t and o.startswith(t + "/") for o in tags)]
    if len(leaves) < int(cfg.get("min_leaves", 3)):
        print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                          "ok": True, "skipped": True,
                          "reason": "under the leaf minimum", "edges": 0}))
        return 0

    prompt = cfg.get("prompt")
    if not prompt:
        print("related_concepts prompt not configured "
              "(jobs.related_concepts.prompt in the cascade map)",
              file=sys.stderr)
        return 1

    revised = note.get("revised") or ""
    text = (revised if revised.strip() else note.get("original") or "")
    text = text[: int(cfg.get("max_chars", 2000))]

    try:
        out = _lib.chat_json(
            provider,
            f"{prompt}\n\n--- CONCEPTS ---\n{', '.join(leaves)}\n"
            f"\n--- NOTE EXCERPT ---\n{text}",
            SCHEMA, max_tokens=int(cfg.get("max_tokens", 800)),
            name="edges", reasoning_effort=cfg.get("reasoning_effort", "medium"))
        valid = set(leaves)
        edges, seen = [], set()
        for e in out.get("edges") or []:
            a, b = str(e.get("from", "")).lower(), str(e.get("to", "")).lower()
            if a in valid and b in valid and a != b:
                key = tuple(sorted((a, b)))
                if key not in seen:
                    seen.add(key)
                    edges.append({"from": key[0], "to": key[1]})
        _lib.es_update(es, note_id, {
            "updated_at": _lib.now_iso(),
            "metadata": {"related_edges": edges},
        })
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except _lib.Transient as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                     "ok": True, "skipped": False, "edges": len(edges)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
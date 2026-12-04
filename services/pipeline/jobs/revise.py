#!/usr/bin/env python3
"""revise: applies the revision declared for the note's doc type.

The treatment lives in the cascade map (document_types.<type>.treatment):
- box: the note's revision is its box; delegated to the blackbox job.
- none: no revision; revised stays empty and abstract/embedding use the
  original.
- format: one chat pass fixing form (grammar, headers, bullets, clarity)
  without adding or removing meaning.

A duration skip may be declared (skip_if_duration_under): under that
duration, no revision runs at all.
"""

import json
import sys

import _lib
import blackbox

SCHEMA = {
    "type": "object",
    "properties": {"revised": {"type": "string"}},
    "required": ["revised"],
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

    types = payload.get("document_types") or {}
    doc_type = note.get("doc_type") or "plaintext"
    treatment = (types.get(doc_type) or {}).get("treatment") or {}
    revision = treatment.get("revision", "format")

    if revision == "box":
        code, box_result = blackbox.build(payload)
        print(json.dumps({"job_type": job.get("job_type"),
                          "note_id": note_id, "ok": code == 0,
                          "delegated": "blackbox", "blackbox": box_result}))
        return code

    if revision == "none":
        print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                          "ok": True, "skipped": "no revision for this type"}))
        return 0

    skip_under = treatment.get("skip_if_duration_under")
    duration = float((note.get("attachment") or {}).get("duration") or 0)
    if skip_under and duration and 0 < duration <= float(skip_under):
        print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                          "ok": True,
                          "skipped": f"duration under {skip_under}s",
                          "reason": "original + abstract only"}))
        return 0

    prompt = cfg.get("prompt")
    if not prompt:
        print("revise prompt not configured (jobs.revise.prompt in "
              "the cascade map)", file=sys.stderr)
        return 1

    original = note.get("original") or ""
    if len(original) > int(cfg.get("max_input_chars", 60000)):
        print(f"text too long for single-pass revision in v1 "
              f"({len(original)} chars)", file=sys.stderr)
        return 1

    try:
        out = _lib.chat_json(
            provider, f"{prompt}\n\n--- NOTE ---\n{original}", SCHEMA,
            max_tokens=int(cfg.get("max_tokens", 6000)), name="revised",
            reasoning_effort=cfg.get("reasoning_effort", "medium"))
        revised = str(out.get("revised", "")).strip()
        if not revised:
            raise _lib.Permanent("revision came back empty")
        _lib.es_update(es, note_id, {"revised": revised,
                                      "updated_at": _lib.now_iso()})
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except _lib.Transient as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                      "ok": True, "revised_len": len(revised)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
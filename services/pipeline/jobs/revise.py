#!/usr/bin/env python3
"""revise: the revised content per doc type.

- ai-conversation: DELEGATED to the blackbox job; the conversation's black
  box is its revision, and the box is a job (this script calls it directly).
- voice notes under the configured duration: NO revision; revised stays
  empty and abstract/embedding fall back to the original.
- everything else: one chat pass with a light formatting prompt.

Single pass, no revision chunking in v1; texts beyond the configured input
limit fail clearly.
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

    doc_type = note.get("doc_type") or ""
    attachment = note.get("attachment") or {}
    duration = float(attachment.get("duration") or 0)

    if doc_type == "ai-conversation":
        code, box_result = blackbox.build(payload)
        print(json.dumps({"job_type": job.get("job_type"),
                          "note_id": note_id, "ok": code == 0,
                          "delegated": "blackbox", "blackbox": box_result}))
        return code

    if duration and 0 < duration <= float(cfg.get("voice_max_secs", 1200)):
        print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                          "ok": True, "skipped": "voice under the duration limit",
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
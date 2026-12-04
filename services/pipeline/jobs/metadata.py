#!/usr/bin/env python3
"""metadata: fills the retrieval index of a note (abstract, keywords, language).

Runs after the note's final text exists: the box for conversations, the
revised when present, else the original. The references job owns
references_count; this job never touches it.

LLM job: the prompt comes from the cascade map (jobs.metadata.prompt). While
it is null, the job fails permanently with a clear message instead of
calling the LLM with a null prompt.
"""

import json
import sys

import _lib

SCHEMA = {
    "type": "object",
    "properties": {
        "abstract": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "language": {"type": "string"},
    },
    "required": ["abstract", "keywords", "language"],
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

    prompt = cfg.get("prompt")
    if not prompt:
        print("metadata prompt not configured (jobs.metadata.prompt in "
              "the cascade map)", file=sys.stderr)
        return 1

    revised = note.get("revised") or ""
    text = (revised if revised.strip() else note.get("original") or "")
    text = text[: int(cfg.get("max_chars", 8000))]

    try:
        extracted = _lib.chat_json(
            provider, f"{prompt}\n\n--- NOTE ---\n{text}", SCHEMA,
            max_tokens=int(cfg.get("max_tokens", 2000)),
            name="ai_extracted",
            reasoning_effort=cfg.get("reasoning_effort", "medium"))
        _lib.es_update(es, note_id, {
            "updated_at": _lib.now_iso(),
            "metadata": {"ai_extracted": {
                "abstract": str(extracted.get("abstract", ""))[:6000],
                "keywords": [str(k) for k in extracted.get("keywords", [])][:30],
                "language": str(extracted.get("language", "")),
            }},
        })
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except _lib.Transient as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                     "ok": True,
                     "abstract_len": len(extracted.get("abstract", "")),
                     "language": extracted.get("language"),
                     "keywords": len(extracted.get("keywords", []))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
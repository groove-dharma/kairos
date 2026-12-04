#!/usr/bin/env python3
"""title: writes the note title (trimmed to the configured max length).

LLM job: the prompt comes from the cascade map (jobs.title.prompt). While it
is null, the job fails permanently with a clear message.
"""

import json
import sys

import _lib

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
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
        print("title prompt not configured (jobs.title.prompt in "
              "the cascade map)", file=sys.stderr)
        return 1

    revised = note.get("revised") or ""
    text = (revised if revised.strip() else note.get("original") or "")
    text = text[: int(cfg.get("max_chars", 8000))]
    max_len = int(cfg.get("title_max", 80))

    try:
        out = _lib.chat_json(
            provider, f"{prompt}\n\n--- NOTE ---\n{text}", SCHEMA,
            max_tokens=int(cfg.get("max_tokens", 500)), name="title",
            reasoning_effort=cfg.get("reasoning_effort", "medium"))
        title = str(out.get("title", "")).strip()
        if len(title) > max_len:  # trim at a word edge when possible
            cut = title[:max_len].rsplit(" ", 1)[0]
            title = cut or title[:max_len]
        if not title:
            raise _lib.Permanent("title came back empty")
        _lib.es_update(es, note_id, {"title": title,
                                      "updated_at": _lib.now_iso()})
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except _lib.Transient as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                     "ok": True, "title": title}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
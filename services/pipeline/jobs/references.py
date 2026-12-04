#!/usr/bin/env python3
"""references: NER over the note through the local GLiNER service.

CPU inference. Writes the raw entities to metadata.references (kept,
not indexed) and the count to ai_extracted.references_count, both in one
partial update. Entity types are declared in the cascade map and adjusted
against real detections.
"""

import json
import sys

import _lib


def main() -> int:
    payload = json.loads(sys.stdin.read())
    job = payload.get("job") or {}
    note = payload.get("note") or {}
    cfg = payload.get("config") or {}
    es = payload.get("es") or {}
    provider = payload.get("provider") or {}
    note_id = job.get("note_id")

    revised = note.get("revised") or ""
    text = (revised if revised.strip() else note.get("original") or "")
    text = text[: int(cfg.get("max_chars", 20000))]

    try:
        entities = _lib.gliner_extract(
            provider, text, cfg.get("entity_types") or [],
            threshold=cfg.get("threshold"), timeout=90)
        kept = [{"text": e.get("text", ""), "label": e.get("label", ""),
                 "score": round(float(e.get("score", 0.0)), 4),
                 "start": e.get("start"), "end": e.get("end")}
                for e in entities if e.get("text")]
        _lib.es_update(es, note_id, {
            "updated_at": _lib.now_iso(),
            "metadata": {
                "references": kept,
                "ai_extracted": {"references_count": len(kept)},
            },
        })
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except _lib.Transient as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                      "ok": True, "count": len(kept)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
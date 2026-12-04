#!/usr/bin/env python3
"""doc_type: deterministic document type detection for a note.

No LLM: a ladder of rules with decreasing confidence over the document_types
table of the cascade map. First match wins; within a rung, the first declared
type wins:
 filename 1.0 > extension 0.9 > magic 0.7 > mime prefix 0.5 > default 0.1.
Notes already carrying a doc_type skip this job upstream; the check here is
the second gate. Writes doc_type plus a detection trace.
"""

import json
import sys

import _lib


def detect(note: dict, types: dict, default_type: str) -> dict:
    original = note.get("original") or ""
    attachment = note.get("attachment") or {}
    key = attachment.get("key") or ""
    name = key.rsplit("/", 1)[-1] if key else ""
    mime = attachment.get("mime") or ""

    for dtype, spec in types.items():
        for pattern in (spec.get("filename_patterns") or []):
            if name and _lib.like_matches(name, pattern):
                return {"doc_type": dtype, "method": "filename",
                        "confidence": 1.0, "matched": pattern}

    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext:
        for dtype, spec in types.items():
            if ext in (spec.get("extensions") or []):
                return {"doc_type": dtype, "method": "extension",
                        "confidence": 0.9, "matched": ext}

    head = original[:500]
    for dtype, spec in types.items():
        patterns = spec.get("magic_patterns") or []
        if patterns and all(_lib.like_matches(head, p) for p in patterns):
            return {"doc_type": dtype, "method": "magic",
                    "confidence": 0.7, "matched": patterns}

    for dtype, spec in types.items():
        for prefix in (spec.get("mime_prefixes") or []):
            if mime.startswith(prefix):
                return {"doc_type": dtype, "method": "mime",
                        "confidence": 0.5, "matched": prefix}

    return {"doc_type": default_type, "method": "default",
            "confidence": 0.1, "matched": None}


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
    except Exception as exc:
        print(f"invalid json payload: {exc}", file=sys.stderr)
        return 1

    job = payload.get("job") or {}
    note = payload.get("note") or {}
    cfg = payload.get("config") or {}
    types = payload.get("document_types") or {}
    es = payload.get("es") or {}
    note_id = job.get("note_id")

    if not note_id:
        print("job payload has no note_id", file=sys.stderr)
        return 1

    if note.get("doc_type"):
        print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                          "ok": True, "doc_type": note["doc_type"],
                          "detection_method": "already_set", "confidence": 1.0}))
        return 0

    decision = detect(note, types, cfg.get("default_type") or "plaintext")
    try:
        _lib.es_update(es, note_id, {
            "doc_type": decision["doc_type"],
            "updated_at": _lib.now_iso(),
            "metadata": {"detection": {
                "method": decision["method"],
                "confidence": decision["confidence"],
            }},
        })
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except _lib.Transient as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                     "ok": True, "doc_type": decision["doc_type"],
                     "detection_method": decision["method"],
                     "confidence": decision["confidence"],
                     "matched": decision["matched"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
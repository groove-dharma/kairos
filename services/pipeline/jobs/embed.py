#!/usr/bin/env python3
"""embed: chunks the note, embeds each chunk, stores the vectors.

Source: revised if non-empty, else the original (a conversation without its
box yet embeds the raw text). Composition: chunk text + "\n" + one
"clustering: " per concept kept. Concepts are filtered by document
frequency (tags appearing in more than max_doc_freq of all notes are
dropped) computed live as a terms aggregation. nomic-embed-text is
symmetric: no query/passage prefixes of any kind. Re-embedding OVERWRITES:
the note's chunks are deleted first. The note's dense_vector is chunk 0's
vector.
"""

import json
import sys

import _lib


def chunk_text(text: str, size: int, overlap: int) -> list:
    """Paragraphs first, then sentences, then hard cuts; tail overlap."""
    paragraphs = [p for p in text.split("\n\n") if p.strip()]
    chunks, current = [], ""
    for para in paragraphs:
        candidate = f"{current}\n\n{para}".strip() if current else para
        if len(candidate) <= size:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = current[-overlap:] if overlap else ""
        for piece in _split_long(para, size):
            merged = f"{current}\n\n{piece}".strip() if current else piece
            chunks.append(merged[:size])
            current = merged[-overlap:] if overlap else ""
    if current.strip():
        chunks.append(current)
    return [c for c in chunks if c.strip()]


def _split_long(para: str, size: int) -> list:
    if len(para) <= size:
        return [para]
    parts, sentences, buf = [], para.split(". "), ""
    for s in sentences:
        cand = f"{buf}. {s}" if buf else s
        if len(cand) <= size:
            buf = cand
            continue
        if buf:
            parts.append(buf)
            buf = ""
        if len(s) <= size:
            buf = s
        else:
            parts.extend(s[i:i + size] for i in range(0, len(s), size))
    if buf:
        parts.append(buf)
    return parts


def _embed_batch(provider: dict, texts: list) -> list:
    base = (provider.get("base_url") or "").rstrip("/")
    if not base:
        raise _lib.Permanent("provider base_url not configured")
    resp = _lib._request(f"{base}/embeddings",
                         {"model": provider["embed_model"], "input": texts},
                         timeout=120)
    data = resp.get("data") or []
    if len(data) != len(texts):
        raise _lib.Transient(f"embeddings returned {len(data)} of {len(texts)}")
    return [d["embedding"] for d in data]


def _keep_concepts(es: dict, tags: list, max_doc_freq: float) -> list:
    """Drop tags whose document frequency exceeds the configured fraction."""
    if not tags:
        return []
    res = _lib.es_search(es, es.get("notes_index") or "kairos-notes", {
        "size": 0,
        "aggs": {"tag_counts": {"terms": {"field": "tags", "size": 5000}}}})
    if res is None:
        # ES briefly unavailable: retry rather than embed an unfiltered
        # composition; the idempotent overwrite makes the redo clean.
        raise _lib.Transient("tag frequency aggregation unavailable")
    total = res.get("hits", {}).get("total", {}).get("value", 0)
    if not total:
        return tags
    counts = {b["key"]: b["doc_count"] for b in
              res.get("aggregations", {}).get("tag_counts", {}).get("buckets", [])}
    return [t for t in tags if counts.get(t, 0) / total <= max_doc_freq]


def main() -> int:
    payload = json.loads(sys.stdin.read())
    job = payload.get("job") or {}
    note = payload.get("note") or {}
    cfg = payload.get("config") or {}
    es = payload.get("es") or {}
    provider = payload.get("provider") or {}
    note_id = job.get("note_id")

    revised = note.get("revised") or ""
    text = revised if revised.strip() else (note.get("original") or "")
    if not text.strip():
        print("nothing to embed (empty note)", file=sys.stderr)
        return 1

    chunks = chunk_text(text, int(cfg.get("chunk_size", 1500)),
                        int(cfg.get("chunk_overlap", 200)))
    if not chunks:
        print("chunker produced no chunks", file=sys.stderr)
        return 1

    embeddings = []
    batch = int(cfg.get("batch_size", 32))
    try:
        tags = _keep_concepts(es, note.get("tags") or [],
                              float(cfg.get("max_doc_freq", 0.8)))
        suffix = " ".join(f"clustering: {t}" for t in tags)
        texts = [f"{c}\n{suffix}" if suffix else c for c in chunks]
        for i in range(0, len(texts), batch):
            embeddings.extend(_embed_batch(provider, texts[i:i + batch]))
        _lib.es_delete_by_query(es, es.get("chunks_index") or "kairos-chunks",
                                "note_id", note_id)
        for i, (content, vector) in enumerate(zip(chunks, embeddings)):
            _lib.es_index(es, es.get("chunks_index") or "kairos-chunks",
                          f"{note_id}:{i}", {
                          "note_id": note_id, "chunk_index": i,
                          "content": content,
                          "model": provider.get("embed_model"),
                          "dense_vector": vector,
                          "created_at": _lib.now_iso(),
                          })
        _lib.es_update(es, note_id, {"dense_vector": embeddings[0],
                                     "updated_at": _lib.now_iso()})
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except _lib.Transient as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                      "ok": True, "chunks": len(chunks),
                      "kept_concepts": len(tags),
                      "model": provider.get("embed_model")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
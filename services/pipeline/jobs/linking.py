#!/usr/bin/env python3
"""linking: note-to-note semantic links (no LLM).

Candidates come from kNN over the notes' chunk-0 vectors. ACCEPTANCE is raw
cosine similarity against a threshold by content kind (0.7 prose, 0.85
code-like) with a hard floor of 0.5 below which nothing links. The blended
score = (1 - tag_weight) * similarity + tag_weight * tag overlap (Jaccard)
is stored as telemetry. Neighbor selection is diversity aware: a candidate
only joins when it is closer to the note than to every already-accepted
neighbor, and the neighbor count adapts to corpus size (log2 of total
notes, clamped to [5, 15]). Links are written reciprocally with a
deterministic _id per direction.

A briefly unavailable ES is a retry (exit 2), never a green zero: linking
is the last step of the chain, nobody re-queues it afterwards.

CAUTION: ES reports kNN cosine similarity as (1 + cos) / 2; the score is
converted back to cosine before any threshold.
"""

import json
import math
import sys

import _lib


def _cos(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _total_notes(es: dict) -> int:
    res = _lib.es_search(es, es.get("notes_index") or "kairos-notes",
                         {"size": 0, "track_total_hits": True,
                          "query": {"match_all": {}}})
    if res is None:
        # ES briefly unavailable: never read as an empty corpus.
        raise _lib.Transient("notes count unavailable")
    return int(res.get("hits", {}).get("total", {}).get("value", 0))


def main() -> int:
    payload = json.loads(sys.stdin.read())
    job = payload.get("job") or {}
    note = payload.get("note") or {}
    cfg = payload.get("config") or {}
    es = payload.get("es") or {}
    note_id = job.get("note_id")

    vector = note.get("dense_vector")
    if not vector:
        print("note has no dense_vector (embed must run first)", file=sys.stderr)
        return 1

    try:
        total = _total_notes(es)
        if total <= 1:
            print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                              "ok": True, "links": 0, "candidates": 0,
                              "reason": "not enough notes to link yet"}))
            return 0

        # Adaptive neighbor count: log2 of corpus size, clamped.
        k = max(5, min(15, int(round(math.log2(max(total, 4))))))
        pool = int(cfg.get("candidate_pool", 50))

        doc_type = note.get("doc_type") or ""
        code_types = set(cfg.get("code_types") or [])
        threshold = float(cfg.get("code_threshold", 0.85) if doc_type in code_types
                          else cfg.get("prose_threshold", 0.7))
        floor = float(cfg.get("min_similarity", 0.5))
        tag_weight = float(cfg.get("tag_weight", 0.3))
        own_tags = set(note.get("tags") or [])

        res = _lib.es_search(es, es.get("notes_index") or "kairos-notes", {
            "knn": {"field": "dense_vector", "query_vector": vector,
                    "k": pool, "num_candidates": int(cfg.get("num_candidates", 100)),
                    "filter": {"bool": {"must_not": {"ids": {"values": [note_id]}}}}},
            "_source": ["tags", "dense_vector"], "size": pool})
        if res is None:
            # ES briefly unavailable: retry instead of a green zero.
            raise _lib.Transient("candidate search unavailable")

        accepted = [] # candidates that joined the neighbor set
        accepted_vectors = []
        for hit in res.get("hits", {}).get("hits", []):
            other = hit.get("_source") or {}
            cosine = 2.0 * float(hit.get("_score", 0.0)) - 1.0 # knn -> cosine
            if cosine < max(floor, threshold):
                continue
            cand_vector = other.get("dense_vector") or []
            if not cand_vector:
                continue
            # Diversity: join only when closer to the note than to any neighbor
            # already accepted (avoids linking a cluster of near-duplicates).
            diverse = all(_cos(cand_vector, v) < cosine for v in accepted_vectors)
            if not diverse:
                continue
            accepted.append({"id": hit["_id"], "vector": cand_vector,
                             "sim": round(cosine, 4), "tags": other.get("tags") or []})
            accepted_vectors.append(cand_vector)
            if len(accepted) >= k:
                break

        links = 0
        for cand in accepted:
            other_tags = set(cand["tags"])
            union = own_tags | other_tags
            overlap = (len(own_tags & other_tags) / len(union)) if union else 0.0
            score = round((1.0 - tag_weight) * cand["sim"]
                          + tag_weight * overlap, 4)
            base_doc = {"sim": cand["sim"], "overlap": round(overlap, 4),
                        "score": score, "method": "knn+tag-overlap",
                        "created_at": _lib.now_iso()}
            # Reciprocal: one doc per direction, deterministic _id each.
            _lib.es_index(es, es.get("links_index") or "kairos-links",
                          f"{note_id}:{cand['id']}",
                          {"from_note_id": note_id, "to_note_id": cand["id"],
                           **base_doc})
            _lib.es_index(es, es.get("links_index") or "kairos-links",
                          f"{cand['id']}:{note_id}",
                          {"from_note_id": cand["id"], "to_note_id": note_id,
                           **base_doc})
            links += 1
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except _lib.Transient as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                      "ok": True, "links": links,
                      "candidates": len(res.get("hits", {}).get("hits", [])),
                      "k": k}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
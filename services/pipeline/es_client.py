"""Async Elasticsearch client for the pipeline: the notes and jobs board.

Claim protocol (the race-free heart):
- claim: GET the job, then update to running with if_seq_no from that GET.
  The handle carries the version FROM THE UPDATE RESPONSE (post-claim), so
  that complete/fail sign with the current version and a 409 means "someone
  re-enqueued this job mid-run".
- complete/fail: update with if_seq_no from OUR claim. 409 = stale result.
- reap: running jobs whose lease expired go back to the retry queue.
- startup checkup (ensure_indices): every work index is materialized before
  the first board read or write; a missing work index is infrastructure to
  build, never an absence to read as empty.
- a transient unavailable ES (shard birth window, overload) reads as
  "retry next cycle", never as a worker death: killing the pod cures
  nothing on the ES side.
"""

import asyncio
import os
from datetime import datetime, timedelta, timezone

from elasticsearch import (AsyncElasticsearch, ApiError, ConnectionError,
                           ConflictError, NotFoundError)

DEFAULT_ES_URL = "http://kairos-master.data.svc.cluster.local:9200"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def now_plus(seconds) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


class PipelineES:
    def __init__(self, url=None, notes_index="kairos-notes", jobs_index="kairos-jobs",
                 lease_secs=720, backoff=(60, 300, 900, 1800), max_attempts=5):
        self.es = AsyncElasticsearch([url or os.environ.get("ES_URL") or DEFAULT_ES_URL])
        self.notes_index = notes_index
        self.jobs_index = jobs_index
        self.lease_secs = lease_secs
        self.backoff = tuple(backoff)
        self.max_attempts = max_attempts

    async def _search(self, **kwargs):
        """Search that reads empty while ES is briefly unavailable (502/503/504).

        A missing index is NOT tolerated: the startup checkup materializes
        the work indexes, so a 404 after boot is a real bug and surfaces
        as a retryable error with the code visible.
        """
        try:
            return await self.es.search(**kwargs)
        except NotFoundError:
            raise
        except ApiError as exc:
            if getattr(exc, "status_code", None) in (502, 503, 504):
                return None # shard birth window or overload: retry next cycle
            raise

    async def ensure_indices(self, names, wait_secs=5.0, attempts=36) -> int:
        """Startup checkup: materialize every missing work index. Returns how
        many it created.

        The index templates install settings and mappings on creation, so an
        index born here is identical to one born from the first document.
        Cold start: retries while ES is briefly unreachable, then raises
        (loud, never silent). A 400 on create means another pod's checkup
        won the race: already created, not an error.
        """
        created = 0
        for name in names:
            for _ in range(attempts):
                try:
                    exists = await self.es.indices.exists(index=name)
                    break
                except (ConnectionError, ApiError) as exc:
                    transient = not isinstance(exc, ApiError) or \
                        getattr(exc, "status_code", None) in (502, 503, 504)
                    if not transient:
                        raise
                    await asyncio.sleep(wait_secs)
            else:
                raise RuntimeError(
                    f"index checkup: ES unreachable after {attempts} attempts "
                    f"while checking '{name}'")
            if exists:
                continue
            try:
                await self.es.indices.create(index=name)
                created += 1
            except ApiError as exc:
                if getattr(exc, "status_code", None) != 400:
                    raise
                # lost the race with the other pod's checkup: already created
        return created

    # ---- notes -----------------------------------------------------------

    async def index_note(self, note_id, doc):
        await self.es.index(index=self.notes_index, id=note_id, document=doc)

    async def get_note(self, note_id):
        try:
            res = await self.es.get(index=self.notes_index, id=note_id)
            return res["_source"]
        except NotFoundError:
            return None

    async def update_note(self, note_id, doc):
        """Partial update with merge retries (parallel writers on one note)."""
        await self.es.update(index=self.notes_index, id=note_id,
                              doc=doc, retry_on_conflict=3)

    # ---- jobs ------------------------------------------------------------

    async def enqueue(self, note_id, job_type, phase, payload=None):
        """Deterministic _id (note:job_type); re-enqueue overwrites (owner decision)."""
        doc = {
            "note_id": note_id, "job_type": job_type, "phase": phase,
            "status": "pending", "attempts": 0,
            "lease_until": None, "next_attempt_at": None,
            "last_error": None, "result": None,
            "payload": payload or {},
            "created_at": now_iso(), "updated_at": now_iso(), "completed_at": None,
        }
        await self.es.index(index=self.jobs_index, id=f"{note_id}:{job_type}", document=doc)

    async def get_job(self, job_id):
        try:
            res = await self.es.get(index=self.jobs_index, id=job_id)
            return res["_source"], res["_seq_no"], res["_primary_term"]
        except NotFoundError:
            return None, None, None

    async def find_candidates(self, limit=10):
        """Pending jobs plus failed jobs whose retry is due, phase order first."""
        query = {"bool": {"should": [
            {"term": {"status": "pending"}},
            {"bool": {"filter": [
                {"term": {"status": "failed"}},
                {"range": {"next_attempt_at": {"lte": "now"}}},
            ]}},
        ], "minimum_should_match": 1}}
        res = await self._search(index=self.jobs_index, query=query,
                                 sort=[{"phase": "asc"}, {"created_at": "asc"}], size=limit)
        if res is None:
            return []
        return [hit["_id"] for hit in res["hits"]["hits"]]

    async def claim(self, job_id):
        """Claim via optimistic concurrency. Returns the handle or None.

        The handle carries the post-claim version (from the update response):
        complete/fail must sign with the version the claim produced, not the
        one that existed before it.
        """
        job, seq, term = await self.get_job(job_id)
        if job is None or job["status"] not in ("pending", "failed"):
            return None
        doc = {
            "status": "running",
            "attempts": int(job.get("attempts", 0)) + 1,
            "lease_until": now_plus(self.lease_secs),
            "updated_at": now_iso(),
        }
        try:
            res = await self.es.update(index=self.jobs_index, id=job_id, doc=doc,
                                       if_seq_no=seq, if_primary_term=term,
                                       retry_on_conflict=0)
        except ConflictError:
            return None # another worker claimed it first
        return {"id": job_id, "seq": res["_seq_no"], "term": res["_primary_term"],
                **job, **doc}

    async def complete(self, handle, result) -> bool:
        doc = {
            "status": "done", "result": result,
            "completed_at": now_iso(), "updated_at": now_iso(),
            "lease_until": None, "next_attempt_at": None, "last_error": None,
        }
        try:
            await self.es.update(index=self.jobs_index, id=handle["id"], doc=doc,
                                 if_seq_no=handle["seq"], if_primary_term=handle["term"],
                                 retry_on_conflict=0)
            return True
        except ConflictError:
            return False # re-enqueued mid-run: our result is stale, discard

    async def fail(self, handle, error, attempts) -> bool:
        """Schedule a retry or bury the job. Returns True when it went dead."""
        dead = attempts >= self.max_attempts
        if dead:
            doc = {
                "status": "dead", "last_error": str(error)[:2000],
                "completed_at": now_iso(), "updated_at": now_iso(),
                "lease_until": None, "next_attempt_at": None,
            }
        else:
            backoff = self.backoff[min(attempts, len(self.backoff)) - 1]
            doc = {
                "status": "failed", "last_error": str(error)[:2000],
                "next_attempt_at": now_plus(backoff), "lease_until": None,
                "updated_at": now_iso(),
            }
        try:
            await self.es.update(index=self.jobs_index, id=handle["id"], doc=doc,
                                 if_seq_no=handle["seq"], if_primary_term=handle["term"],
                                 retry_on_conflict=0)
        except ConflictError:
            return False
        return dead

    async def reap_expired(self) -> int:
        """Return lease-expired running jobs to the retry queue (worker died)."""
        query = {"bool": {"filter": [
            {"term": {"status": "running"}},
            {"range": {"lease_until": {"lte": "now"}}},
        ]}}
        res = await self._search(index=self.jobs_index, query=query, size=50)
        if res is None:
            return 0
        reaped = 0
        for hit in res["hits"]["hits"]:
            job, seq, term = await self.get_job(hit["_id"])
            if job is None or job["status"] != "running":
                continue # moved between search and get
            handle = {"id": hit["_id"], "seq": seq, "term": term}
            await self.fail(handle, "lease expired (worker died mid-run)",
                            int(job.get("attempts", 0)))
            reaped += 1
        return reaped

    # ---- read side (API) --------------------------------------------------

    async def search_jobs(self, note_id=None, size=50):
        if note_id:
            query = {"term": {"note_id": note_id}}
            sort = [{"phase": "asc"}, {"created_at": "asc"}]
        else:
            query = {"match_all": {}}
            sort = [{"created_at": "desc"}]
        res = await self._search(index=self.jobs_index, query=query, sort=sort, size=size)
        if res is None:
            return []
        return [{"id": hit["_id"], **hit["_source"]} for hit in res["hits"]["hits"]]

    async def job_stats(self):
        res = await self._search(index=self.jobs_index, query={"match_all": {}}, size=0,
                                 aggs={"by_status": {"terms": {"field": "status"}}})
        if res is None:
            return {}
        return {bucket["key"]: bucket["doc_count"]
                for bucket in res["aggregations"]["by_status"]["buckets"]}

    async def close(self):
        await self.es.close()
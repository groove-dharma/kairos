#!/usr/bin/env python3
"""Pipeline worker: claims jobs from the ES board and runs their scripts."""

import asyncio
import logging

import pipeline_config as cfg
from es_client import PipelineES
from runner import EXIT_SUCCESS, run_script

log = logging.getLogger("worker")


def _excluded_steps(config: dict, note: dict) -> set:
    """Steps this note's doc type declares to skip (treatment.steps.not_include)."""
    types = config.get("document_types") or {}
    doc_type = note.get("doc_type") or ""
    treatment = (types.get(doc_type) or {}).get("treatment") or {}
    steps = treatment.get("steps") or {}
    return set(steps.get("not_include") or [])


def _revision_job(config: dict, note: dict) -> str:
    """The job that fills the revision step for this note's doc type.

    The cascade map's treatment table determines it; the worker only
    applies what the yaml declares. box -> the blackbox job (it owns the
    archivist prompt, its model and its config); every other treatment
    -> revise, which reports its own skips."""
    types = config.get("document_types") or {}
    doc_type = note.get("doc_type") or ""
    treatment = (types.get(doc_type) or {}).get("treatment") or {}
    if treatment.get("revision") == "box":
        return "blackbox"
    return "revise"


def _expand_followups(config: dict, job_type: str, excluded: set) -> list:
    """Followups to queue after job_type, with excluded steps skipped.

    An excluded step is never queued; its own followups take its place,
    recursively, so the chain never breaks past a skipped step. The filter
    applies at queueing time: jobs already sitting in the queue run anyway.
    """
    out, queued, visited = [], set(), set()

    def walk(job: str):
        if job in visited:
            return
        visited.add(job)
        for f in cfg.followups_of(config, job):
            if f in excluded:
                walk(f)
            elif f not in queued:
                queued.add(f)
                out.append(f)

    walk(job_type)
    return out


async def execute_job(es: PipelineES, config: dict, handle: dict):
    job_type = handle["job_type"]
    note_id = handle["note_id"]

    note = await es.get_note(note_id)
    if note is None:
        await es.fail(handle, "note not found", handle["attempts"])
        log.error("job %s for note %s: note not found", job_type, note_id)
        return

    job_cfg = cfg.get_job(config, job_type)
    payload = {
        "job": {k: v for k, v in handle.items() if k not in ("seq", "term")},
        "note": note,
        # The job's prompt travels inside config: every LLM script reads
        # cfg["prompt"] (jobs.<job>.prompt in the cascade map). The job
        # payload still wins the merge, per the runner contract.
        "config": {**(job_cfg.get("config") or {}),
                   "prompt": job_cfg.get("prompt"),
                   **(handle.get("payload") or {})},
        "provider": {**cfg.provider_view(config), "model": cfg.resolve_model(config, job_type)},
        "es": cfg.es_view(config),
        "document_types": config.get("document_types") or {},
    }

    outcome = await run_script(cfg.script_path(config, job_type), payload,
                               cfg.timeout_of(config, job_type))
    code = outcome["exit_code"]

    if code == EXIT_SUCCESS:
        ok = await es.complete(handle, outcome["result"])
        if not ok:
            log.warning("job %s for note %s superseded (re-enqueued); result discarded",
                        job_type, note_id)
            return
        log.info("job %s done for note %s", job_type, note_id)
        excluded = _excluded_steps(config, note)
        queued_followups = _expand_followups(config, job_type, excluded)
        for f in cfg.followups_of(config, job_type):
            if f not in queued_followups:
                log.info("skipped step %s for note %s (not_include)", f, note_id)
        for followup in queued_followups:
            target = followup
            if followup == "revise":
                target = _revision_job(config, note)
            await es.enqueue(note_id, target,
                             cfg.get_job(config, target).get("phase", 0))
            log.info("queued followup %s for note %s", target, note_id)
    else:
        error = outcome["error"] or f"exit code {code}"
        dead = await es.fail(handle, error, handle["attempts"])
        log.log(logging.ERROR if dead else logging.WARNING,
                "job %s attempt %d failed (%s)%s", job_type, handle["attempts"], error,
                " -> dead" if dead else " -> retry scheduled")


async def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("elastic_transport.transport").setLevel(logging.WARNING) # silence per-request INFO noise
    config = cfg.load_config()
    wcfg = config.get("worker") or {}
    es_view = cfg.es_view(config)
    es = PipelineES(
        url=es_view["url"],
        notes_index=es_view["notes_index"],
        jobs_index=es_view["jobs_index"],
        lease_secs=int(wcfg.get("lease_secs", 720)),
        backoff=tuple(wcfg.get("backoff_secs", [60, 300, 900, 1800])),
        max_attempts=int(wcfg.get("max_attempts", 5)),
    )
    concurrency = int(wcfg.get("concurrency", 3))
    poll_secs = float(wcfg.get("poll_secs", 2))
    try:
        log.info("pipeline worker up: %d job(s) declared, concurrency=%d, poll=%ss",
                 len(config["jobs"]), concurrency, poll_secs)
        # Failsafe: the board must exist before the first board read.
        created = await es.ensure_indices([
            es_view["notes_index"], es_view["jobs_index"],
            es_view["chunks_index"], es_view["links_index"],
        ])
        if created:
            log.info("startup index checkup: created %d missing index(es)", created)
        reaped = await es.reap_expired()
        if reaped:
            log.info("startup reap: %d lease-expired job(s) returned to the retry queue", reaped)

        active = set()
        while True:
            for task in [t for t in active if t.done()]:
                active.discard(task)
                if not task.cancelled() and task.exception():
                    log.error("job task crashed: %s", task.exception())

            await es.reap_expired()

            while len(active) < concurrency:
                candidates = await es.find_candidates(limit=concurrency)
                claimed = 0
                for job_id in candidates:
                    if len(active) >= concurrency:
                        break
                    handle = await es.claim(job_id)
                    if handle is None:
                        continue
                    active.add(asyncio.create_task(execute_job(es, config, handle)))
                    claimed += 1
                if claimed == 0:
                    break # queue drained; nothing to do this cycle

            await asyncio.sleep(poll_secs)
    finally:
        await es.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
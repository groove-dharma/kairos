#!/usr/bin/env python3
"""Pipeline worker: claims jobs from the ES board and runs their scripts."""

import asyncio
import logging

import pipeline_config as cfg
from es_client import PipelineES
from runner import EXIT_SUCCESS, run_script

log = logging.getLogger("worker")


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
        "config": {**(job_cfg.get("config") or {}), **(handle.get("payload") or {})},
        "provider": {**cfg.provider_view(config), "model": cfg.resolve_model(config, job_type)},
        "es": cfg.es_view(config),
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
        for followup in cfg.followups_of(config, job_type):
            await es.enqueue(note_id, followup, cfg.get_job(config, followup).get("phase", 0))
            log.info("queued followup %s for note %s", followup, note_id)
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
                    break  # queue drained; nothing to do this cycle

            await asyncio.sleep(poll_secs)
    finally:
        await es.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
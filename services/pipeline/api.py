#!/usr/bin/env python3
"""Pipeline API: creates notes and enqueues the cascade entry."""

import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import pipeline_config as cfg
from es_client import PipelineES, now_iso

config = cfg.load_config()
es_view = cfg.es_view(config)
wcfg = config.get("worker") or {}
es = PipelineES(
    url=es_view["url"],
    notes_index=es_view["notes_index"],
    jobs_index=es_view["jobs_index"],
    lease_secs=int(wcfg.get("lease_secs", 720)),
    backoff=tuple(wcfg.get("backoff_secs", [60, 300, 900, 1800])),
    max_attempts=int(wcfg.get("max_attempts", 5)),
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await es.close()


app = FastAPI(title="kairos pipeline", version="0.1.0", lifespan=lifespan)


class NoteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    original: str = Field(min_length=1)
    doc_type: str | None = None
    source: str = "manual"
    title: str | None = None
    tags: list[str] = Field(default_factory=list)
    metadata: dict | None = None
    attachment: dict | None = None
    conversation_id: str | None = None
    box_index: int | None = None
    covers_until: str | None = None
    created_at: str | None = None  # ISO; lets the capture daemon set the real recording time


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/notes")
async def create_note(body: NoteCreate):
    note_id = str(uuid.uuid4())
    now = now_iso()
    doc = {
        "original": body.original,
        "revised": "",
        "title": body.title or "",
        "doc_type": body.doc_type or "",
        "tags": body.tags,
        "created_at": body.created_at or now,
        "updated_at": now,
        "source": body.source,
    }
    if body.metadata is not None:
        doc["metadata"] = {"ai_extracted": body.metadata}
    if body.attachment is not None:
        doc["attachment"] = body.attachment
    if body.conversation_id is not None:
        doc["conversation_id"] = body.conversation_id
    if body.box_index is not None:
        doc["box_index"] = body.box_index
    if body.covers_until is not None:
        doc["covers_until"] = body.covers_until

    await es.index_note(note_id, doc)

    # Entry logic (owner decision): a note born with a doc_type skips phase 1.
    entry = cfg.entry_job(config)
    queued = []
    if body.doc_type:
        for followup in cfg.followups_of(config, entry):
            await es.enqueue(note_id, followup,
                             cfg.get_job(config, followup).get("phase", 0))
            queued.append(followup)
    else:
        await es.enqueue(note_id, entry, cfg.get_job(config, entry).get("phase", 0))
        queued.append(entry)

    return {"id": note_id, "queued": queued}


@app.get("/notes/{note_id}")
async def get_note(note_id: str):
    note = await es.get_note(note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="note not found")
    return {"id": note_id, "note": note}


@app.get("/jobs")
async def list_jobs(note_id: str | None = None):
    return {"jobs": await es.search_jobs(note_id)}


@app.get("/jobs/stats")
async def jobs_stats():
    return {"stats": await es.job_stats()}
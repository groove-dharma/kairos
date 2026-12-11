#!/usr/bin/env python3
"""Pipeline API: creates notes, receives attachments, enqueues the cascade."""

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from starlette.datastructures import UploadFile as RawUploadFile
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
    # Failsafe: the board must exist before the first note or job is written.
    created = await es.ensure_indices([
        es_view["notes_index"], es_view["jobs_index"],
        es_view["chunks_index"], es_view["links_index"],
    ])
    if created:
        print(f"startup index checkup: created {created} missing index(es)")
    yield
    await es.close()


APP_VERSION = os.environ.get("PIPELINE_VERSION") # the chart's appVersion, injected by the deployment; bumping it rolls the pods

app = FastAPI(title="kairos pipeline", version=APP_VERSION or "dev", lifespan=lifespan)


@app.get("/health")
async def health():
    body = {"status": "ok"}
    if APP_VERSION:
        body["app_version"] = APP_VERSION
    return body


class NoteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    original: str = Field(default="") # voice notes are born empty; transcribe fills it
    doc_type: str | None = None
    source: str = "manual"
    title: str | None = None
    tags: list[str] = Field(default_factory=list)
    metadata: dict | None = None
    attachment: dict | None = None
    conversation_id: str | None = None
    box_index: int | None = None
    covers_until: str | None = None
    created_at: str | None = None # ISO; lets the capture daemon set the real recording time


# Recordings carry their real time in the filename (device-local).
FILENAME_TS = re.compile(r"(\d{4}-\d{2}-\d{2})_(\d{2}-\d{2}-\d{2})")
TZ_DISPOSITIVO = os.environ.get("TZ_DISPOSITIVO", "Europe/Madrid")
# The old daemon moved shorter recordings to audios-cortos; the api rejects them.
MIN_AUDIO_SECS = 3.0


def _s3_client():
    import minio
    endpoint = os.environ.get(
        "S3_ENDPOINT", "http://minio.data.svc.cluster.local:9000"
    ).replace("http://", "").replace("https://", "")
    return minio.Minio(endpoint,
                       access_key=os.environ["S3_ACCESS_KEY"],
                       secret_key=os.environ["S3_SECRET_KEY"],
                       secure=False)


def _duration_of(data: bytes) -> float | None:
    """Measured from the received file, not from any declared field."""
    with tempfile.NamedTemporaryFile(suffix=".bin") as tmp:
        tmp.write(data)
        tmp.flush()
        out = subprocess.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", tmp.name],
            capture_output=True, text=True, timeout=30)
        if out.returncode != 0 or not out.stdout.strip():
            return None
        try:
            return float(out.stdout.strip())
        except ValueError:
            return None


def _recorded_at(provided: str | None, filename: str) -> str:
    """Real recording time: explicit field first, else the filename
    convention (2026-12-07_17-22-58.aac, device-local time), else now.
    Born correct instead of patched after (the old daemon's UPDATE)."""
    if provided:
        return provided
    m = FILENAME_TS.search(filename or "")
    if m:
        try:
            naive = datetime.strptime(f"{m.group(1)} {m.group(2)}",
                                       "%Y-%m-%d %H-%M-%S")
            local = naive.replace(tzinfo=ZoneInfo(TZ_DISPOSITIVO))
            return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return now_iso()


def _initial_queue(doc_type: str) -> list[str]:
    """First jobs for a note born with its doc_type set: the entry job's
    followups with the type's not_include applied (an excluded step's own
    dependents take its place, so the chain never breaks). Mirrors the
    worker's expansion at birth time."""
    entry = cfg.entry_job(config)
    types = config.get("document_types") or {}
    treatment = (types.get(doc_type) or {}).get("treatment") or {}
    excluded = set((treatment.get("steps") or {}).get("not_include") or [])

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

    walk(entry)
    return out


async def _create_note(body: NoteCreate) -> dict:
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

    # Entry logic: a note born with a doc_type skips phase 1.
    queued = _initial_queue(body.doc_type) if body.doc_type else [cfg.entry_job(config)]
    for job_type in queued:
        await es.enqueue(note_id, job_type,
                         cfg.get_job(config, job_type).get("phase", 0))
    return {"id": note_id, "queued": queued}


async def _create_audio_note(request: Request) -> dict:
    """A voice note is born WITH its audio: note + object storage + attachment
    card + cascade enqueue in one atomic call. The card is inside the note
    before transcribe can ever read it: the two-step race is gone by design."""
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, RawUploadFile):
        raise HTTPException(status_code=400,
                            detail="multipart note requires a 'file' field")
    data = await upload.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty file")

    duration = _duration_of(data)
    if duration is None:
        raise HTTPException(status_code=400, detail="not a measurable audio file")
    if duration < MIN_AUDIO_SECS:
        raise HTTPException(status_code=400,
                            detail=f"audio too short: {duration:.2f}s "
                            f"(minimum {MIN_AUDIO_SECS}s)")

    bucket, key = "audios", (upload.filename or f"{uuid.uuid4()}.bin")
    try:
        mc = _s3_client()
        mc.put_object(bucket, key, io.BytesIO(data), length=len(data),
                      content_type=upload.content_type or "application/octet-stream")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"object storage: {exc}")

    doc_type = form.get("doc_type")
    if not isinstance(doc_type, str) or not doc_type.strip():
        doc_type = "voice-memo-semantic"
    created_at = form.get("created_at")
    if not isinstance(created_at, str):
        created_at = None

    card = {
        "bucket": bucket,
        "key": key,
        "bytes": len(data),
        "mime": upload.content_type or "application/octet-stream",
        "sha256": hashlib.sha256(data).hexdigest(),
        "duration": duration,
    }
    note_id = str(uuid.uuid4())
    await es.index_note(note_id, {
        "original": "",
        "revised": "",
        "title": "",
        "doc_type": doc_type,
        "tags": [],
        "created_at": _recorded_at(created_at, upload.filename or ""),
        "updated_at": now_iso(),
        "source": "audio",
        "attachment": card,
    })

    queued = _initial_queue(doc_type)
    for job_type in queued:
        await es.enqueue(note_id, job_type,
                         cfg.get_job(config, job_type).get("phase", 0))
    return {"id": note_id, "queued": queued, "attachment": card}


@app.post("/notes")
async def create_note(request: Request):
    """JSON: text and conversation notes. Multipart: voice notes, born with
    their audio. No note type that needs transcribe can be born without it."""
    ctype = (request.headers.get("content-type") or "").lower()
    if ctype.startswith("multipart/"):
        return await _create_audio_note(request)
    try:
        body = NoteCreate(**await request.json())
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"invalid note body: {exc}")
    if body.doc_type and body.doc_type not in (config.get("document_types") or {}):
        raise HTTPException(status_code=422,
                            detail=f"unknown doc_type: {body.doc_type}")
    if body.source == "audio" or (body.doc_type
            and "transcribe" in _initial_queue(body.doc_type)):
        raise HTTPException(status_code=422,
                            detail="voice notes arrive with their audio: post the "
                                   "multipart form (file, optional doc_type, "
                                   "optional created_at)")
    return await _create_note(body)


@app.post("/notes/{note_id}/attachment")
async def upload_attachment(note_id: str, file: UploadFile = File(...)):
    """Transport: stores the file in object storage and writes the note's
    attachment card (bucket, key, bytes, mime, sha256, measured duration).
    Kept for replacements and the capture tooling; creation goes through
    the multipart path."""
    note = await es.get_note(note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="note not found")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty file")

    bucket = "audios"
    key = file.filename or f"{note_id}.bin"
    try:
        mc = _s3_client()
        mc.put_object(bucket, key, io.BytesIO(data), length=len(data),
                      content_type=file.content_type or "application/octet-stream")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"object storage: {exc}")

    duration = _duration_of(data)
    sha256 = hashlib.sha256(data).hexdigest()
    await es.update_note(note_id, {
        "attachment": {
            "bucket": bucket,
            "key": key,
            "bytes": len(data),
            "mime": file.content_type or "application/octet-stream",
            "sha256": sha256,
            "duration": duration,
        },
        "updated_at": now_iso(),
    })
    return {"bucket": bucket, "key": key, "bytes": len(data),
            "sha256": sha256, "duration": duration}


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
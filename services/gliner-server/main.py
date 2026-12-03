#!/usr/bin/env python3
"""Minimal GLiNER NER server

API mirrors fortemi's gliner.rs client, so pipeline scripts and the
original's documented behavior speak the same protocol:
GET  /health   -> {"status": "healthy", "model": "..."} (503 while loading)
POST /extract  {"text", "entity_types", "threshold"?}
              -> {"entities": [...], "model": "...", "text_length": N}
"""
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from gliner import GLiNER
from pydantic import BaseModel, Field

MODEL = os.environ.get("GLINER_MODEL", "urchade/gliner_multi-v2.1")

state = {"model": None}


@asynccontextmanager
async def lifespan(app: FastAPI):
    state["model"] = GLiNER.from_pretrained(MODEL)
    yield


app = FastAPI(title="gliner-server", version="0.1.0", lifespan=lifespan)


class ExtractRequest(BaseModel):
    text: str = Field(min_length=1)
    entity_types: list[str] = Field(default_factory=list)
    threshold: float | None = None


@app.get("/health")
async def health():
    if state["model"] is None:
        raise HTTPException(status_code=503, detail="model loading")
    return {"status": "healthy", "model": MODEL}


@app.post("/extract")
async def extract(req: ExtractRequest):
    if state["model"] is None:
        raise HTTPException(status_code=503, detail="model loading")
    kwargs = {"threshold": req.threshold} if req.threshold is not None else {}
    entities = state["model"].predict_entities(req.text, req.entity_types, **kwargs)
    return {
        "entities": [
            {"text": e["text"], "label": e["label"], "score": round(float(e["score"]), 4),
             "start": e["start"], "end": e["end"]}
            for e in entities
        ],
        "model": MODEL,
        "text_length": len(req.text),
    }
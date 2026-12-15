"""Loads and resolves pipeline.yaml (the cascade map)."""

import os
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE_DIR / "pipeline.yaml"
REQUIRED_KEYS = ("entry", "provider", "jobs")


def load_config(path=None) -> dict:
    config_path = Path(path or os.environ.get("PIPELINE_CONFIG") or DEFAULT_CONFIG)
    cfg = yaml.safe_load(config_path.read_text())
    for key in REQUIRED_KEYS:
        if key not in cfg:
            raise ValueError(f"pipeline config missing key: {key}")
    return cfg


def entry_job(cfg) -> str:
    return cfg["entry"]


def get_job(cfg, job_type: str) -> dict:
    job = cfg["jobs"].get(job_type)
    if job is None:
        raise ValueError(f"unknown job type: {job_type}")
    return job


def followups_of(cfg, job_type: str) -> list:
    return list(get_job(cfg, job_type).get("followups") or [])


def script_path(cfg, job_type: str) -> str:
    return str((BASE_DIR / get_job(cfg, job_type)["script"]).resolve())


def timeout_of(cfg, job_type: str) -> int:
    return int(get_job(cfg, job_type).get("timeout_secs", 600))


def resolve_model(cfg, job_type: str):
    """chat -> provider chat model; embed -> provider embed model; null ->
    None. Any other value is a literal model name passed through as-is:
    a job can pin a specific model without adding a provider key."""
    kind = get_job(cfg, job_type).get("model")
    if kind is None:
        return None
    return cfg["provider"].get(f"{kind}_model", kind)


def provider_view(cfg) -> dict:
    p = cfg["provider"]
    return {
        "base_url": p["base_url"],
        "chat_model": p["chat_model"],
        "embed_model": p["embed_model"],
        "gliner_url": (cfg.get("gliner") or {}).get("url"),
    }


def es_view(cfg) -> dict:
    """Connection info handed to scripts (they write to ES directly)."""
    return {
        "url": os.environ.get("ES_URL", "http://kairos-master.data.svc.cluster.local:9200"),
        "notes_index": cfg.get("notes_index", "kairos-notes"),
        "jobs_index": cfg.get("jobs_index", "kairos-jobs"),
        "chunks_index": cfg.get("chunks_index", "kairos-chunks"),
        "links_index": cfg.get("links_index", "kairos-links"),
    }
#!/usr/bin/env python3
"""transcribe: audio attachment to text, written as the note's original.

Downloads the attachment from MinIO, measures with ffprobe, converts only
formats the transcription endpoint does not accept, and sends one multipart
request per piece to the attestation proxy: the proxy is the single door
to Tinfoil for chat, embeddings and audio alike.

Long audio: the upstream caps ONE call at duration_threshold seconds
(vllm's max audio decode). Audio at or above the threshold is split into
sequential chunks of chunk_secs with ffmpeg's segment muxer; each chunk
goes through the same single-call path (primary, then fallback on
refusal); the texts are joined in order into the note's original.
"""

import asyncio
import glob
import json
import os
import subprocess
import sys
import tempfile

import _lib

SUPPORTED_FORMATS = ("mp3", "mov", "mp4", "m4a")


def _ffprobe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-show_entries",
         "format=duration,format_name", "-of", "json", path],
        capture_output=True, text=True, timeout=30, check=True).stdout
    fmt = json.loads(out).get("format", {})
    duration = float(fmt["duration"]) if "duration" in fmt else None
    return duration, fmt.get("format_name")


def _needs_conversion(format_name):
    if not format_name:
        return True
    return not any(f in format_name.lower() for f in SUPPORTED_FORMATS)


def _convert_mp3(src, dst):
    return subprocess.run(
        ["ffmpeg", "-i", src, "-codec:a", "libmp3lame", "-b:a", "128k",
         "-nostdin", "-nostats", "-loglevel", "error", "-y", dst],
        capture_output=True, text=True, timeout=300).returncode == 0


def _segment(src, tmp, chunk_secs):
    """Split the audio into sequential mp3 chunks, re-encoded (robust
    boundaries; same codec path as the plain conversion)."""
    pattern = os.path.join(tmp, "chunk_%03d.mp3")
    subprocess.run(
        ["ffmpeg", "-i", src, "-f", "segment", "-segment_time", str(chunk_secs),
         "-codec:a", "libmp3lame", "-b:a", "128k", "-nostdin", "-nostats",
         "-loglevel", "error", "-y", pattern],
        capture_output=True, text=True, timeout=600, check=True)
    return sorted(glob.glob(os.path.join(tmp, "chunk_*.mp3")))


def _http_call(base_url, path, name, content_type, model, timeout):
    """One multipart POST to the proxy's /audio/transcriptions."""
    import aiohttp

    async def call():
        with open(path, "rb") as f:
            content = f.read()
        data = aiohttp.FormData()
        data.add_field("file", content, filename=name, content_type=content_type)
        data.add_field("model", model)
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{base_url}/audio/transcriptions", data=data,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status != 200:
                    raise RuntimeError(f"proxy answered {resp.status}: {body}")
                return body

    return asyncio.run(call())


def _transcribe_one(base_url, path, name, content_type, primary, fallback,
                    request_timeout):
    """One file through the call path: primary, fallback on refusal."""
    model = primary
    try:
        resp = _http_call(base_url, path, name, content_type, model,
                          request_timeout)
    except Exception as exc:
        if model == primary:
            print(f"primary refused ({exc}); falling back", file=sys.stderr)
            model = fallback
            resp = _http_call(base_url, path, name, content_type, model,
                              request_timeout)
        else:
            raise
    text = (resp.get("text") or "").strip()
    return model, text


def main() -> int:
    payload = json.loads(sys.stdin.read())
    job = payload.get("job") or {}
    note = payload.get("note") or {}
    cfg = payload.get("config") or {}
    provider = payload.get("provider") or {}
    es = payload.get("es") or {}
    note_id = job.get("note_id")

    base_url = (provider.get("base_url") or "").rstrip("/")
    if not base_url:
        print("no provider base_url in the job payload; check pipeline.yaml",
              file=sys.stderr)
        return 1

    attachment = note.get("attachment") or {}
    bucket = attachment.get("bucket") or cfg.get("bucket") or "audios"
    key = attachment.get("key") or ""
    if not key:
        print("note has no attachment key to transcribe", file=sys.stderr)
        return 1

    try:
        import minio
        endpoint = os.environ.get(
            "S3_ENDPOINT", "http://minio.data.svc.cluster.local:9000"
        ).replace("http://", "").replace("https://", "")
        mc = minio.Minio(endpoint,
                         access_key=os.environ["S3_ACCESS_KEY"],
                         secret_key=os.environ["S3_SECRET_KEY"],
                         secure=False)

        with tempfile.TemporaryDirectory() as tmp:
            suffix = os.path.splitext(key)[1] or ".m4a"
            src = os.path.join(tmp, "audio" + suffix)
            mc.fget_object(bucket, key, src)

            duration, format_name = _ffprobe(src)
            threshold = float(cfg.get("duration_threshold", 600))
            chunk_secs = int(cfg.get("chunk_secs", 300))
            request_timeout = float(cfg.get("request_timeout", 60))
            primary = cfg.get("primary_model", "voxtral-small-24b")
            fallback = cfg.get("fallback_model", "whisper-large-v3-turbo")

            chunks = 1
            if duration and duration >= threshold:
                # The upstream caps one call: split and go piece by piece.
                pieces = _segment(src, tmp, chunk_secs)
                if not pieces:
                    raise _lib.Permanent("segmenter produced no chunks")
                chunks = len(pieces)
                texts, used = [], None
                for piece in pieces:
                    model, text = _transcribe_one(
                        base_url, piece, os.path.basename(piece),
                        "audio/mpeg", primary, fallback, request_timeout)
                    used = model
                    if text:
                        texts.append(text)
                model = used
                text = "\n\n".join(texts)
            else:
                forward = src
                name = os.path.basename(key)
                content_type = "application/octet-stream"
                if _needs_conversion(format_name):
                    mp3 = os.path.join(tmp, "audio.mp3")
                    if _convert_mp3(src, mp3):
                        forward = mp3
                        name = name.rsplit(".", 1)[0] + ".mp3"
                        content_type = "audio/mpeg"
                model, text = _transcribe_one(
                    base_url, forward, name, content_type,
                    primary, fallback, request_timeout)

            if not text:
                raise _lib.Permanent("transcription came back empty")

            _lib.es_update(es, note_id, {
                "original": text,
                "updated_at": _lib.now_iso(),
                "metadata": {"transcription": {
                    "model": model, "duration": duration, "chunks": chunks,
                }},
            })
    except _lib.Permanent as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyError as exc:
        print(f"missing env {exc}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        print(f"ffprobe/ffmpeg failed: {exc.stderr or exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"transcribe failed: {exc}", file=sys.stderr)
        return 2

    print(json.dumps({"job_type": job.get("job_type"), "note_id": note_id,
                      "ok": True, "text_len": len(text),
                      "duration": duration, "model": model, "chunks": chunks}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
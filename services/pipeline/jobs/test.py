#!/usr/bin/env python3
"""Test job: exercises the worker->script contract end to end without any LLM.

Config keys (from pipeline.yaml or the job payload, payload wins):
  sleep_secs  int   seconds to sleep before finishing (timeout kill testing)
  fail        bool  exit 1 (failed path)
  retry       bool  exit 2 (retry path)
"""

import json
import sys
import time


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
    except Exception as exc:
        print(f"invalid json payload: {exc}", file=sys.stderr)
        return 1

    cfg = payload.get("config") or {}
    sleep_secs = float(cfg.get("sleep_secs", 0))
    if sleep_secs > 0:
        time.sleep(sleep_secs)

    if cfg.get("fail"):
        print("test job forced failure", file=sys.stderr)
        return 1
    if cfg.get("retry"):
        print("test job forced retry", file=sys.stderr)
        return 2

    job = payload.get("job") or {}
    result = {
        "job_type": job.get("job_type"),
        "note_id": job.get("note_id"),
        "slept_secs": sleep_secs,
        "ok": True,
    }
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
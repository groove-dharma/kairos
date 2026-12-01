"""Runs a job script as a subprocess and interprets its exit code.

Contract (agreed with the owner):
- stdin:  JSON {job, note, config, provider, es}
- stdout: JSON result on success
- exit 0 success, 1 failed, 2 retry; the worker kills the process on timeout.
- config is the yaml job config merged with the job payload (payload wins).
"""

import asyncio
import json
import sys
from pathlib import Path

EXIT_SUCCESS = 0
EXIT_FAILED = 1
EXIT_RETRY = 2
EXIT_TIMEOUT = -1
EXIT_LAUNCH_ERROR = -2


async def run_script(script_path, payload, timeout_secs) -> dict:
    """Returns {exit_code, result, error}."""
    if not Path(script_path).is_file():
        return {"exit_code": EXIT_LAUNCH_ERROR, "result": None,
                "error": f"script not found: {script_path}"}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(script_path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(json.dumps(payload).encode("utf-8")),
            timeout=timeout_secs,
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return {"exit_code": EXIT_TIMEOUT, "result": None,
                "error": f"timeout after {timeout_secs}s"}

    err_text = stderr.decode(errors="replace").strip()
    if proc.returncode == EXIT_SUCCESS:
        try:
            result = json.loads(stdout.decode("utf-8") or "null")
        except json.JSONDecodeError:
            # Non-JSON stdout on success: keep it as telemetry instead of failing.
            result = {"stdout_raw": stdout.decode(errors="replace")[:4000]}
        return {"exit_code": EXIT_SUCCESS, "result": result, "error": None}
    return {"exit_code": proc.returncode, "result": None,
            "error": err_text[-2000:] or f"exit code {proc.returncode}"}
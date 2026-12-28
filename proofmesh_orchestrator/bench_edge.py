"""Exercise a disposable loopback PMEV L1 queue, with no workers or callbacks."""
# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness

from __future__ import annotations

from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time

from .transport.http_pool import HttpEndpointClient


class _ProtocolError(Exception):
    """Only fixed, non-sensitive diagnostics may cross this boundary."""


def _environment(state: Path) -> dict[str, str]:
    # Do not inherit any caller PM_VERIFY_* variables, proxies or credentials.
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    env.update(
        TEMP=str(state),
        TMP=str(state),
        TMPDIR=str(state),
        PM_VERIFY_STATE=str(state),
        PM_VERIFY_BIND="127.0.0.1:0",
        PM_VERIFY_CAPABILITY="lean4:l1",
        PM_VERIFY_ENVIRONMENT="env-v1",
        PM_VERIFY_SUBMIT_TOKEN=secrets.token_hex(32),
        PM_VERIFY_RECEIPT_KEY=secrets.token_hex(32),
        PM_VERIFY_HOLD_QUARANTINE_NOTICES="1",
    )
    return env


def _listener(proc: subprocess.Popen, log: Path) -> str:
    # Use the port assigned by the OS, never a hand-picked or remote endpoint.
    deadline = time.monotonic() + 20
    pattern = re.compile(rb'\blistener="L1"\s+address=127\.0\.0\.1:([0-9]{1,5})\s')
    with log.open("rb") as stream:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise _ProtocolError("PMEV exited before the L1 listener was ready")
            stream.seek(0)
            match = pattern.search(stream.read(65536))
            if match and 0 < int(match[1]) <= 65535:
                return f"http://127.0.0.1:{int(match[1])}"
            time.sleep(0.05)
    raise _ProtocolError("PMEV L1 loopback listener timed out")


def _post(client: HttpEndpointClient, path: str, body: dict, expected: int = 200) -> dict:
    response = client.request("POST", path, json_body=body, retry_on_429=False)
    if response.status != expected or len(response.body) >= 262144:
        raise _ProtocolError(f"Unexpected PMEV response to {path} (HTTP {response.status})")
    value = response.json()
    if not isinstance(value, dict):
        raise _ProtocolError("PMEV did not return a JSON object")
    return value


def _exercise(client: HttpEndpointClient, payload: dict) -> dict:
    request = payload["request"]
    lookup = {"request_id": request["request_id"]}

    def queued() -> None:
        view = _post(client, "/v1/status", lookup)
        if (
            view.get("request") != request
            or view.get("state") != "queued"
            or type(view.get("attempts")) is not int
            or view["attempts"] != 0
            or "signed" not in view
            or view["signed"] is not None
            or view.get("draft_result") is not None
        ):
            raise _ProtocolError("PMEV status did not match an unsigned, unattempted L1 job")

    for expected in ("enqueued", "replayed"):
        ack = _post(client, "/v1/enqueue-lean", payload)
        if ack.get("status") != expected or ack.get("request_id") != lookup["request_id"]:
            raise _ProtocolError(f"PMEV did not acknowledge the same request as {expected}")
        queued()

    # A valid, different envelope under the same ID must not replace the job.
    new_work = "edge-conflict" if request["work_id"] != "edge-conflict" else "edge-other"
    conflict = {**payload, "request": {**request, "work_id": new_work}}
    if _post(client, "/v1/enqueue-lean", conflict, 409).get("error") != "request_conflict":
        raise _ProtocolError("PMEV did not report request_conflict")
    queued()
    return {
        "ok": True,
        "detail": "PMEV L1 queue protocol checked. No worker executed this proof.",
        "enqueue": "enqueued",
        "replay": "replayed",
        "conflict_http": 409,
        "state": "queued",
        "attempts": 0,
        "signed": None,
        "verification_status": "unverified",
    }


def check_edge(binary: Path, payload: dict) -> dict:
    """Run a trusted local pmev-server once. Success measures protocol only."""
    try:
        request = payload.get("request") if isinstance(payload, dict) else None
        if (
            not isinstance(request, dict)
            or request.get("capability") != "lean4:l1"
            or request.get("environment_id") != "env-v1"
            or not isinstance(request.get("request_id"), str)
            or not isinstance(request.get("work_id"), str)
            or not isinstance(payload.get("source"), str)
            or request.get("content_sha256") != hashlib.sha256(payload["source"].encode()).hexdigest()
        ):
            raise _ProtocolError("Expected an env-v1 L1 request with the matching source digest")
        binary = binary.resolve()
        if not binary.is_file() or (os.name == "nt" and binary.suffix.lower() != ".exe"):
            raise _ProtocolError("Local PMEV server binary unavailable")
        with tempfile.TemporaryDirectory(prefix="edge-lab-") as tmp:
            state = Path(tmp).resolve()
            env = _environment(state)
            log = state / "startup.log"
            with log.open("wb") as stderr:
                proc = subprocess.Popen(
                    [str(binary)], cwd=state, env=env,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                try:
                    address = _listener(proc, log)
                    with closing(HttpEndpointClient(
                        address, bearer_token=env["PM_VERIFY_SUBMIT_TOKEN"], timeout_secs=10
                    )) as client:
                        return _exercise(client, payload)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
    except _ProtocolError as exc:
        return {"ok": False, "detail": str(exc)}
    except (OSError, ValueError, RuntimeError, TypeError, subprocess.SubprocessError):
        # Do not forward paths, logs, request contents, secrets or transport errors.
        return {"ok": False, "detail": "Local PMEV startup, transport or cleanup failed"}

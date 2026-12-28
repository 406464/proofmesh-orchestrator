"""Offline assertions and an opt-in real PMEV queue test."""
# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from proofmesh_orchestrator import bench_edge
from proofmesh_orchestrator.transport import HttpResponse, UncertainWriteError


def payload() -> dict:
    signature = "theorem EdgeLab.even : (1000 : Nat) % 2 = 0"
    source = f"import Init\n{signature} := by decide\n"
    return {
        "request": {
            "schema_version": 1, "request_id": "edge-lab-req",
            "project_id": "edge-lab", "bench_id": "lean4-proof", "manifest_version": "0.1.0",
            "work_id": "smoke-1", "work_version": 1, "delivery_id": "delivery-1",
            "capability": "lean4:l1", "environment_id": "env-v1",
            "content_sha256": hashlib.sha256(source.encode()).hexdigest(),
        },
        "source": source,
        "signatures": [signature],
        "allowed_imports": ["Init"],
        "submitter_member_id": "member-submitter",
    }


def response(data: dict, code: int = 200) -> HttpResponse:
    return HttpResponse(code, {}, json.dumps(data).encode())


class EdgeProbeTests(unittest.TestCase):
    def test_isolated_env(self) -> None:
        inherited = {
            "PM_VERIFY_EDGE_BIND": "unused",
            "PM_VERIFY_HOST_URL": "unused",
            "PM_VERIFY_RECEIPT_KEY": "unused",
            "HTTP_PROXY": "unused",
        }
        with patch.dict(os.environ, inherited):
            a = bench_edge._environment(Path.cwd())
            b = bench_edge._environment(Path.cwd())
        self.assertEqual(a["PM_VERIFY_BIND"], "127.0.0.1:0")
        self.assertEqual(a["PM_VERIFY_HOLD_QUARANTINE_NOTICES"], "1")
        self.assertNotIn("unused", a.values())
        self.assertNotIn("PM_VERIFY_HOST_URL", a)
        self.assertNotIn("PM_VERIFY_EDGE_BIND", a)
        for key in ("PM_VERIFY_RECEIPT_KEY", "PM_VERIFY_SUBMIT_TOKEN"):
            self.assertNotEqual(a[key], b[key])

    def test_invalid_digest_and_draft_rejected_before_launch(self) -> None:
        for key, value in (("environment_id", "other"), ("capability", "lean4:l1-draft"),
                           ("content_sha256", "0" * 64)):
            data = payload()
            data["request"][key] = value
            with patch.object(bench_edge.subprocess, "Popen") as popen:
                self.assertFalse(bench_edge.check_edge(Path("unused"), data)["ok"])
                popen.assert_not_called()

    def test_status_must_be_unsigned_and_bound_to_original(self) -> None:
        data = payload()
        req = data["request"]
        ack = response({"request_id": req["request_id"], "status": "enqueued"})
        base = {"request": req, "attempts": 0, "state": "queued"}
        for changes in ({}, {"signed": {}}, {"signed": None, "attempts": 1},
                        {"signed": None, "request": {**req, "work_id": "other"}}):
            client = Mock()
            client.request.side_effect = [ack, response({**base, **changes})]
            with self.assertRaises(bench_edge._ProtocolError):
                bench_edge._exercise(client, data)
            self.assertEqual(client.request.call_count, 2)

    def test_uncertain_post_not_replayed_and_child_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pmev-server.exe"
            path.touch()
            with (
                patch.object(bench_edge.subprocess, "Popen") as popen,
                patch.object(bench_edge, "_listener", return_value="http://127.0.0.1:1"),
                patch.object(bench_edge, "HttpEndpointClient") as transport,
            ):
                proc = popen.return_value
                proc.poll.return_value = None
                client = transport.return_value
                client.request.side_effect = UncertainWriteError("private-test-context")
                result = bench_edge.check_edge(path, payload())
                self.assertFalse(result["ok"])
                self.assertNotIn("private-test-context", json.dumps(result))
                client.request.assert_called_once()
                client.close.assert_called_once()
                proc.terminate.assert_called_once()
                proc.wait.assert_called_once()
                self.assertFalse(popen.call_args.kwargs["cwd"].exists())

    @unittest.skipUnless(os.environ.get("PMEV_TEST_SERVER"), "set PMEV_TEST_SERVER to run PMEV")
    def test_real_queue_roundtrip(self) -> None:
        data = payload()
        before = json.dumps(data)
        result = bench_edge.check_edge(Path(os.environ["PMEV_TEST_SERVER"]), data)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "queued")
        self.assertIsNone(result["signed"])
        self.assertEqual(result["attempts"], 0)
        self.assertEqual(result["verification_status"], "unverified")
        self.assertEqual(result["enqueue"], "enqueued")
        self.assertEqual(result["replay"], "replayed")
        self.assertEqual(result["conflict_http"], 409)
        self.assertEqual(json.dumps(data), before)

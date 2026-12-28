# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Offline board invariants and HTTP checks using only a loopback listener."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from proofmesh_orchestrator.bench import main, serve, smoke
from proofmesh_orchestrator.bench_board import BAD, BASE, LEASE_SECONDS, Board, Problem, submission

CLAIM = {"work_version": 1, "expected_epoch": 0}
LEAN = {"available": True, "version": "fake", "reason": ""}
EVEN = "r1-even"


def verdict(source):
    return {"status": "rejected" if BAD in source else "passed", "passed": BAD not in source, "detail": "test", "version": "fake"}


class LocalBenchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.now = 1_800_000_000
        self.verify = Mock(side_effect=verdict)
        self.board = Board(self.directory, verify=self.verify, clock=lambda: self.now)

    def rejects(self, status, func, *args):
        with self.assertRaises(Problem) as err:
            func(*args)
        self.assertEqual(err.exception.code, status)

    def test_no_stealing_or_advancing_the_round_with_an_active_lease(self):
        lease = self.board.claim(EVEN, "Ada", CLAIM)
        self.rejects(409, self.board.claim, EVEN, "Bob", CLAIM)
        self.rejects(409, self.board.release, EVEN, "Bob", lease["lease_epoch"])
        self.rejects(409, self.board.submit, EVEN, "Bob", submission(lease, "try1"))
        self.rejects(409, self.board.new_round, 1)
        self.verify.assert_not_called()
        self.board.release(EVEN, "Ada", lease["lease_epoch"])
        self.assertEqual(self.board.new_round(1), {"round": 2})
        self.rejects(409, self.board.new_round, 1)
        self.rejects(404, self.board.claim, EVEN, "Bob", CLAIM)

    def test_expired_lease_cannot_commit_after_successor_wins(self):
        first = self.board.claim(EVEN, "Ada", CLAIM)

        def during_check(source):
            self.now += LEASE_SECONDS
            next_claim = dict(CLAIM, expected_epoch=first["lease_epoch"])
            second = self.board.claim(EVEN, "Bob", next_claim)
            self.assertEqual(second["lease_epoch"], first["lease_epoch"] + 1)
            self.verify.side_effect = verdict
            self.board.submit(EVEN, "Bob", submission(second, "winner"))
            return verdict(source)

        self.verify.side_effect = during_check
        self.rejects(409, self.board.submit, EVEN, "Ada", submission(first, "stale"))
        self.assertEqual([t["author_id"] for t in self.board.state()["trials"]], ["Bob"])

    def test_concurrent_duplicate_delivery_is_recorded_once(self):
        work = self.board.claim(EVEN, "Ada", CLAIM)
        body = submission(work, "double")
        barrier = threading.Barrier(2, timeout=5)

        def simultaneous(source):
            barrier.wait()
            return verdict(source)

        self.verify.side_effect = simultaneous
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(self.board.submit, EVEN, "Ada", body) for _ in range(2)]
            a, b = [f.result(timeout=10) for f in futures]
        self.assertEqual(a, b)
        self.assertEqual(self.board.state()["trials"], [a])

    def test_reopen_keeps_receipts_idempotent_and_root_locked(self):
        work = self.board.claim(EVEN, "Ada", CLAIM)
        body = submission(work, "once")
        result = self.board.submit(EVEN, "Ada", body)
        reopened = Board(self.directory, verify=self.verify, clock=lambda: self.now)
        self.assertEqual(reopened.delivery(result["delivery_id"]), result)
        self.assertEqual(reopened.submit(EVEN, "Ada", body), result)
        self.rejects(409, reopened.submit, EVEN, "Ada", submission(work, "once", negative=True))
        self.rejects(409, reopened.claim, "r1-pair", "Ada", CLAIM)
        self.verify.assert_called_once()

    def test_rejects_modified_content_and_unexpected_acceptance(self):
        work = self.board.claim(EVEN, "Ada", CLAIM)
        body = submission(work, "source")
        for changes in ({"content": json.dumps({"proof_body": "by exact rfl"})},
                        {"source": "import Init"}, {"config_sha256": "0" * 64}):
            self.rejects(422, self.board.submit, EVEN, "Ada", dict(body, **changes))
        self.verify.assert_not_called()
        self.verify.side_effect = lambda _: verdict("positive")
        self.rejects(503, self.board.submit, EVEN, "Ada", submission(work, "bad", negative=True))
        self.assertFalse(self.board.state()["trials"])

    def test_infrastructure_failure_keeps_lease_without_recording_a_counterexample(self):
        work = self.board.claim(EVEN, "Ada", CLAIM)
        self.verify.side_effect = lambda _: {"status": "error", "passed": False, "detail": "timeout"}
        self.rejects(503, self.board.submit, EVEN, "Ada", submission(work, "error", negative=True))
        current = self.board.state()
        self.assertFalse(current["trials"])
        self.assertEqual(current["items"][0]["holder_id"], "Ada")

    @patch("webbrowser.open")
    def test_launcher_reuses_an_existing_board(self, browser):
        with serve(self.board, lean=LEAN) as url:
            self.assertEqual(main(["--open", "--port", url.rsplit(":", 1)[1]]), 0)
            browser.assert_called_once_with(url + "/")

    @patch("webbrowser.open")
    def test_launcher_on_unused_port(self, browser):
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with patch("proofmesh_orchestrator.bench.bench_lean.probe", return_value=LEAN), \
                patch("proofmesh_orchestrator.bench.time.sleep", side_effect=KeyboardInterrupt):
            self.assertEqual(main(["--open", "--port", str(port), "--state", str(self.directory)]), 0)
        browser.assert_called_once_with(f"http://127.0.0.1:{port}/")

    def test_http_guards_then_full_unsigned_round(self):
        with serve(self.board, lean=LEAN) as url:
            for headers, expected in [
                ({"Host": "foreign.invalid"}, 403),
                ({"Origin": "https://foreign.invalid"}, 403),
                ({"Content-Type": "text/plain"}, 415),
                ({"X-Lab-Member": "in valid"}, 422),
                ({"Content-Length": "8193"}, 413),
            ]:
                with self.subTest(headers=headers):
                    conn = HTTPConnection(url.split("://")[1], timeout=5)
                    try:
                        conn.request("POST", f"{BASE}/work/{EVEN}/claim", json.dumps(CLAIM),
                                     {"Content-Type": "application/json", "X-Lab-Member": "Ada", **headers})
                        self.assertEqual(conn.getresponse().status, expected)
                    finally:
                        conn.close()
            self.verify.assert_not_called()
            result = smoke(url)
            self.assertTrue(result["root_passed"])
            self.assertFalse(result["verified_by_host"])
            self.assertEqual(self.verify.call_count, 4)

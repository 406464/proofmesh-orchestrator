# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Unit tests and a live check when the pinned compiler is installed."""

from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from proofmesh_orchestrator import bench_lean

GOOD = "import Init\ntheorem Trial.sum : 1 + 2 = 3 := by decide\n"
BAD = "import Init\ntheorem Trial.sum : 1 + 2 = 4 := by decide\n"


class LocalLeanTests(unittest.TestCase):
    def test_rejects_placeholders_and_unsupported_commands_before_execution(self):
        with patch.object(bench_lean, "_run") as run:
            for text in ("", "import Init", "theorem t : True := by sorry",
                         "theorem t : False := by admit", "axiom bogus : False\n" + GOOD,
                         "unsafe def x := 1\n" + GOOD, "import Lake\n" + GOOD,
                         GOOD + "#eval 3", GOOD + "\x00", "x" * 16_385 + GOOD):
                with self.subTest(text=text[:20]):
                    self.assertFalse(bench_lean.verify(text)["passed"])
            run.assert_not_called()

    def test_override_does_not_fall_back_to_path_or_elan(self):
        with patch.dict("os.environ", {"PM_BENCH_LEAN": "lean"}), patch.object(bench_lean, "_run") as run:
            self.assertFalse(bench_lean.probe()["available"])
            self.assertFalse(bench_lean.verify(GOOD)["passed"])
            run.assert_not_called()

    @patch.object(bench_lean, "_executable", return_value=Path("/local/lean"))
    def test_wrong_version_and_timeout_fail_closed(self, _exe):
        with patch.object(bench_lean, "_run", return_value=subprocess.CompletedProcess([], 0, b"4.35.0\n")) as run:
            self.assertFalse(bench_lean.verify(GOOD)["passed"])
            self.assertEqual(run.call_count, 1)
        timeout = subprocess.TimeoutExpired("lean", 20)
        with patch.object(bench_lean, "_run", side_effect=timeout):
            self.assertFalse(bench_lean.probe()["available"])
            self.assertFalse(bench_lean.verify(GOOD)["passed"])

    def test_diagnostics_only_expose_location(self):
        output = b'{"severity":"error","pos":{"line":2,"column":10},"data":"private text"}'
        self.assertEqual(bench_lean._failure(output), "Lean 编译未通过，首个错误在第 2 行、第 11 列。")
        self.assertNotIn("private text", bench_lean._failure(b"private text\x00"))

    def test_real_pinned_lean_positive_and_negative(self):
        info = bench_lean.probe()
        if not info["available"]:
            self.skipTest(info["reason"])
        self.assertEqual(info["version"], "4.36.0")
        positive = bench_lean.verify(GOOD)
        self.assertTrue(positive["passed"], positive)
        negative = bench_lean.verify(BAD)
        self.assertFalse(negative["passed"], negative)
        self.assertIn("第 2 行", negative["detail"])
        self.assertEqual(negative["status"], "rejected")
        self.assertEqual(positive["status"], "passed")

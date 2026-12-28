# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Only loopback HTTP, a new database, and the pinned Lean compiler."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

from proofmesh_orchestrator import bench, bench_board as board, bench_lean, cli
from proofmesh_orchestrator.transport.http_pool import HttpEndpointClient

CLAIM = {"work_version": 1, "expected_epoch": 0}


class RootRoundTest(unittest.TestCase):
    def test_split_review_reopen_and_distinct_members(self):
        def verify(text):
            ok = board.BAD not in text
            return dict(status="passed" if ok else "rejected", passed=ok, detail="", version="stub")

        with tempfile.TemporaryDirectory() as tmp:
            test = board.Board(Path(tmp), verify=verify)
            with bench.serve(test, lean={"available": True}) as url, contextlib.closing(
                HttpEndpointClient(url, timeout_secs=20)
            ) as http:
                def call(path, member="Ada", data=None, status=200):
                    res = http.request("GET" if data is None else "POST", path, json_body=data,
                                       headers={"X-Lab-Member": member})
                    self.assertEqual(res.status, status, path)
                    return res.json()

                wid = board.BASE + "/work/r2-"
                call("/lab/root-rounds", data={"round": 1})
                start = call("/lab/state")
                self.assertEqual([item["node"] for item in start["items"]], ["pair"])
                self.assertEqual(start["items"][0]["samples"], [])
                self.assertEqual(call(board.BASE + "/work?claimable=true")["items"], [])
                self.assertFalse(call("/lab/export")["plan"]["automatic_import"])
                call(wid+"pair/claim", data=CLAIM, status=409)
                call(wid+"even", status=404)

                def decision(action, revision, member, expected=200):
                    return call("/lab/reviews", member, dict(round=2, revision=revision,
                                template=start["split"]["template"], action=action), expected)

                call("/lab/reviews", data=dict(round=2, revision=0, template={"method":"other"},
                                              action="propose"), status=422)
                decision("propose", 0, "Bob")
                decision("approve", 1, "Bob", 403)
                decision("approve", 1, "Mallory", 403)
                decision("return", 1, "Cara")
                decision("approve", 1, "Cara", 409)
                decision("propose", 2, "Ada")
                self.assertEqual(board.Board(Path(tmp)).state()["split"]["phase"], "pending")
                decision("approve", 3, "Bob")
                decision("approve", 3, "Bob", 409)
                self.assertEqual(len(call("/lab/state")["items"]), 3)
                a=call(wid+"even/claim", "Ada", CLAIM)
                call(wid+"odd/claim", "ada", CLAIM, 409)
                b=call(wid+"odd/claim", "Bob", CLAIM)
                call(wid+"even/deliveries", "Ada", board.submission(a,"even"))
                call(wid+"odd/deliveries", "Bob", board.submission(b,"bad",negative=True))
                call(wid+"pair/claim", data=CLAIM, status=409)
                attempt2 = dict(CLAIM, expected_epoch=1)
                call(wid+"odd/claim", "Ada", attempt2, 409)
                b=call(wid+"odd/claim", "Bob", attempt2)
                call(wid+"odd/deliveries", "Bob", board.submission(b,"odd"))
                root=call(wid+"pair/claim", "Ada", CLAIM)
                self.assertIn(board.PLAN.replan_steps[0].glue_proof, root["source"])
                result=call(wid+"pair/deliveries", "Ada", board.submission(root,"root"))
                self.assertTrue(result["local_result"]["passed"])
                self.assertIsNone(result["signed"])
                self.assertEqual(result["verification_status"],"unverified")
                call("/lab/rounds",data={"round":2})
                self.assertIsNone(call("/lab/state")["split"])

    def test_real_root_uses_generated_proof_and_rejects_invalid_glue(self):
        if not bench_lean.probe()["available"]:
            self.skipTest("requires Lean 4.36.0")
        with tempfile.TemporaryDirectory() as tmp:
            test = board.Board(Path(tmp))
            for name in ("even","odd"):
                w=test.claim("r1-"+name, "Ada", CLAIM)
                self.assertTrue(test.submit(w["work_id"],"Ada",board.submission(w,name))["local_result"]["passed"])
            actual = board.PLAN
            bad = replace(actual.replan_steps[0], glue_proof="exact EdgeLab.even")
            with patch.object(board,"PLAN",replace(actual,replan_steps=(bad,))):
                root=test.claim("r1-pair", "Ada", CLAIM)
                self.assertIn("by exact EdgeLab.even",root["source"])
                rec=test.submit("r1-pair","Ada",board.submission(root,"invalid-pair"))
                self.assertEqual(rec["local_result"]["status"], "rejected")
                self.assertIsNone(rec["signed"])
                self.assertEqual(test.state()["items"][2]["status"], "open")
            root=test.claim("r1-pair","Ada",dict(CLAIM,expected_epoch=1))
            rec=test.submit("r1-pair","Ada",board.submission(root,"valid-pair"))
            self.assertEqual(rec["local_result"]["status"], "passed")
            self.assertEqual(rec["source_sha256"], board.digest(root["source"]))

    def test_cli_does_not_assume_unknown_evidence_is_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"stats.json"
            path.write_text("{}",encoding="utf8")
            for args,key in [(["audit-shadow"],"gate_passed"),
                             (["check-drain","--stats",str(path)],"ready_to_switch")]:
                output=io.StringIO()
                with contextlib.redirect_stdout(output):
                    status=cli.main([*args,"--shadow-db",str(Path(tmp)/"absent.db")])
                self.assertEqual(status,1)
                self.assertFalse(json.loads(output.getvalue())[key])
            path.write_text('{"sampled_at_ms":0,"sampled_at_ms":1}',encoding="utf8")
            with contextlib.redirect_stderr(io.StringIO()):
                status=cli.main(["audit-shadow","--shadow-db",str(Path(tmp)/"absent.db"),
                                 "--evidence",str(path)])
            self.assertEqual(status,2)

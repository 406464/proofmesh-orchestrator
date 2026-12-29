# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import unittest

from proofmesh_orchestrator.ceremony import CeremonySpec, build_ceremony_plan
from proofmesh_orchestrator.cutover import (
    WindowEvidence, audit_shadow_window, check_d12_drain_ready, summarize_shadow,
)


def _hex_key(byte_val: int) -> str:
    return f"{byte_val:02x}" * 32


# PMEV 671820f0, crates/pmev-server/src/shadow.rs: SCHEMA.
SCHEMA = """
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY,
    lane TEXT NOT NULL,
    request_id TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    primary_status INTEGER NOT NULL,
    primary_code TEXT NOT NULL,
    candidate_status INTEGER,
    candidate_code TEXT,
    class TEXT,
    kind TEXT,
    at_ms INTEGER NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS jobs (
    lane TEXT NOT NULL,
    request_id TEXT NOT NULL,
    request_sha256 TEXT NOT NULL,
    capability TEXT NOT NULL,
    followed INTEGER NOT NULL DEFAULT 0,
    primary_verdict TEXT,
    candidate_verdict TEXT,
    class TEXT,
    kind TEXT,
    polls INTEGER NOT NULL DEFAULT 0,
    next_poll_ms INTEGER NOT NULL DEFAULT 0,
    deadline_ms INTEGER NOT NULL,
    at_ms INTEGER NOT NULL,
    PRIMARY KEY (lane, request_id)
) STRICT;
CREATE INDEX IF NOT EXISTS jobs_open ON jobs (lane, next_poll_ms) WHERE class IS NULL;
CREATE TABLE IF NOT EXISTS lost (id INTEGER PRIMARY KEY CHECK (id = 1), count INTEGER NOT NULL) STRICT;
INSERT OR IGNORE INTO lost VALUES (1, 0);
"""


class ShadowTests(unittest.TestCase):
    now = 1_700_000_000_000  # Historical fixture, including when exercised through the CLI.
    start = now - 72 * 3_600_000

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "shadow #1%.db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.ingress = {}
        self.add("same", self.start)
        self.add("second", self.now, verdict="rejected")
        self.add("same", self.now - 1000, lane="AXIOMS")
        self.db.execute("""
            INSERT INTO submissions(lane,request_id,endpoint,primary_status,primary_code,
                                    candidate_status,candidate_code,class,kind,at_ms)
            VALUES ('L1','same','/v1/enqueue-lean',200,'replayed',202,'enqueued',
                    'expected','enqueued_or_replayed',?)
        """, (self.now - 1,))
        self.db.commit()
        key = ("L1", sha256(b"same").hexdigest())
        self.ingress[key] = (self.ingress[key][0], 2)
        self.metrics = dict(host_counts={"L1": [3, 2], "AXIOMS": [1, 1]},
                            observation_start_ms=self.start, observation_end_ms=self.now,
                            sampled_at_ms=self.now, interruptions=0, pending_quarantine_notices=0)
        self.empty = dict(queued_jobs=0, leased_jobs=0, busy_slots=0, active_leases=0,
                          pending_quarantine_notices=0, sampled_at_ms=self.now,
                          dispatch_stopped=True)

    def add(self, name, at, lane="L1", verdict="passed"):
        digest = sha256(("input-" + name).encode()).hexdigest()
        self.ingress[lane, sha256(name.encode()).hexdigest()] = (digest, 1)
        self.db.execute("""
            INSERT INTO submissions(lane,request_id,endpoint,primary_status,primary_code,
                                    candidate_status,candidate_code,class,kind,at_ms)
            VALUES (?,?,'/v1/enqueue-lean',202,'enqueued',200,'enqueued','match','acknowledged',?)
        """, (lane, name, at))
        self.db.execute("""
            INSERT INTO jobs(lane,request_id,request_sha256,capability,followed,primary_verdict,
                             candidate_verdict,class,kind,deadline_ms,at_ms)
            VALUES (?,?,?,?,1,?,?,'match','verdict',?,?)
        """, (lane, name, digest, "lean4:" + lane.lower(), verdict, verdict, at + 30000, at))

    def evidence(self):
        proof = WindowEvidence(self.start, self.now, True, self.ingress, 0, 0, len(self.ingress), True, 30)
        return {**self.metrics, "window": proof}

    def audit(self, **overrides):
        return audit_shadow_window(self.path, now_ms=self.now, evidence={**self.evidence(), **overrides})

    def fill_formal_window(self):
        for n in range(2997):
            self.add(f"evidence-{n}", self.start + n * 86000)
        self.db.commit()
        self.metrics["host_counts"]["L1"] = [3000, 2999]

    def drain(self, **overrides):
        return check_d12_drain_ready({**self.empty, **overrides},
                                     shadow_db_path=self.path, now_ms=self.now)

    def change(self, sql):
        self.db.execute(sql)
        self.db.commit()

    def test_whole_journal_per_lane_success_and_drain(self):
        before = self.path.read_bytes()
        report = self.audit()
        self.assertEqual(report.reasons, ("insufficient_compared_jobs=3<3000",))
        trial = summarize_shadow(self.path, min_compared=3, now_ms=self.now)
        self.assertTrue(trial["target_met"])
        self.assertNotIn("gate_passed", trial)
        self.assertNotIn("ready_to_switch", trial)
        self.assertEqual(report.compared_jobs, 3)
        self.assertEqual(report.per_lane_compared, {"L1": 2, "AXIOMS": 1})
        self.assertEqual(report.per_lane_submissions, {"L1": 3, "AXIOMS": 1})
        self.assertTrue(self.drain().ready_to_switch)
        self.assertEqual(self.path.read_bytes(), before)
        # Missing Host evidence must not silently fall back to the journal.
        self.assertFalse(audit_shadow_window(self.path, min_compared=3,
                                             now_ms=self.now).gate_passed)
        self.assertFalse(audit_shadow_window(self.path, evidence=self.metrics,
                                             now_ms=self.now).gate_passed)

    def test_every_required_measurement_must_be_present_and_fresh(self):
        self.fill_formal_window()
        self.assertTrue(self.audit().gate_passed)
        self.assertFalse(self.audit(window=None).gate_passed)
        for name in self.metrics:
            with self.subTest(missing=name):
                self.assertFalse(self.audit(**{name: None}).gate_passed)
        for overrides in [
            dict(interruptions=1), dict(interruptions=False),
            dict(observation_start_ms=self.start + 1),
            dict(observation_end_ms=self.now + 1),
            dict(sampled_at_ms=self.now - 60_001),
            dict(sampled_at_ms=self.now + 1),
            dict(pending_quarantine_notices=3), dict(pending_quarantine_notices=-1),
            dict(host_counts={"L1": [3001, 3000]}),
            dict(host_counts={"L1": [2999, 2999], "AXIOMS": [2, 1]}),  # same totals, wrong lanes
            dict(host_counts={"L1": [3000, 3000], "AXIOMS": [1, 1]}),
            dict(host_counts={"L1": [3000, 2999], "AXIOMS": [1, 1], "L2": [1, 1]}),
            dict(host_counts={"L1": [3000, 2999], "AXIOMS": [1, True]}),
        ]:
            with self.subTest(overrides=overrides):
                self.assertFalse(self.audit(**overrides).gate_passed)
        for opts in [dict(window_hours=1), dict(window_hours=float("nan")),
                     dict(min_compared=True), dict(min_compared=0),
                     dict(pending_quarantine_notices=1, require_quarantine_outbox_clean=False)]:
            report = audit_shadow_window(self.path, now_ms=self.now, evidence=self.evidence(), **opts)
            self.assertFalse(report.gate_passed)

    def test_default_3000_job_window(self):
        self.fill_formal_window()
        report = self.audit()
        self.assertTrue(report.gate_passed, report.reasons)
        self.assertEqual(report.compared_jobs, 3000)
        self.assertEqual(report.submission_gaps, 0)

    def test_historical_missing_mirror_is_closed_not_inflight(self):
        self.add("archived", self.start - 1)
        self.change("""UPDATE jobs SET followed=0, class='inconclusive', kind='not_mirrored',
                    candidate_verdict=NULL WHERE request_id='archived'""")
        self.change("""UPDATE submissions SET class='inconclusive', kind='plan_unavailable',
                    candidate_code='plan_rejected',candidate_status=422 WHERE request_id='archived'""")
        drain = self.drain()
        self.assertTrue(drain.outgoing_drained)
        self.assertEqual(drain.shadow_inflight_jobs, 0)
        self.assertEqual(drain.closed_uncompared_jobs, 1)
        self.assertEqual(drain.unknown_shadow_jobs, 0)
        self.assertIn("closed_uncompared_jobs=1", drain.reasons)
        self.assertFalse(drain.ready_to_switch)
        self.assertFalse(self.audit().gate_passed)
        self.assertFalse(self.drain(active_leases=1).outgoing_drained)
        self.assertIsNone(self.drain(busy_slots=None).outgoing_drained)
        self.assertIsNone(self.drain(sampled_at_ms=self.now - 1).outgoing_drained)

    def test_closed_timeout_and_missing_terminal_fields_are_distinct(self):
        self.change("""UPDATE jobs SET class='inconclusive',kind='candidate_unsettled',
                    candidate_verdict=NULL WHERE request_id='second'""")
        self.change("UPDATE jobs SET kind=NULL WHERE lane='AXIOMS'")
        summary = summarize_shadow(self.path, min_compared=1000, now_ms=self.now)
        self.assertEqual(summary["closed_uncompared_jobs"], 1)
        self.assertEqual(summary["unknown_shadow_jobs"], 1)
        self.assertEqual(summary["shadow_inflight_jobs"], 0)
        self.assertFalse(summary["target_met"])
        self.assertFalse(self.drain().ready_to_switch)
        self.change("UPDATE jobs SET class=NULL,kind=NULL WHERE request_id='second'")
        self.assertEqual(self.drain().shadow_inflight_jobs, 1)
        self.assertEqual(self.drain().closed_uncompared_jobs, 0)

    def test_diagnostic_cli_does_not_leak_or_certify(self):
        from contextlib import redirect_stdout
        import io
        import json
        from proofmesh_orchestrator.cli import main

        args = ["summarize-shadow", "--shadow-db", str(self.path), "--min-compared", "2"]
        with redirect_stdout(io.StringIO()) as stream:
            self.assertEqual(main(args), 0)
        view = json.loads(stream.getvalue())
        self.assertEqual(view["scope"], "diagnostic")
        self.assertEqual(view["submissions"], 4)
        self.assertEqual(view["total_jobs"], 3)
        self.assertTrue(view["target_met"])
        self.assertNotIn("same", stream.getvalue())
        self.assertNotIn(sha256(b"same").hexdigest(), stream.getvalue())
        self.assertNotIn("gate_passed", view)
        self.assertNotIn("ready_to_switch", view)
        self.change("DROP TABLE lost")
        with redirect_stdout(io.StringIO()) as stream:
            self.assertEqual(main(args), 1)
        self.assertIsNone(json.loads(stream.getvalue())["target_met"])

    def test_whole_journal_serialized_evidence_and_replay_counts(self):
        from dataclasses import asdict

        self.fill_formal_window()
        proof = asdict(self.evidence()["window"])
        proof["ingress"] = [dict(lane=lane, id_hash=h, request_sha256=fp, sends=n)
                            for (lane, h), (fp, n) in self.ingress.items()]
        self.assertTrue(self.audit(window=proof).gate_passed)
        proof["ingress"][0]["sends"] = 1
        self.assertIn("missing_or_inconsistent_external_evidence", self.audit(window=proof).reasons)
        proof["ingress"][0]["sends"] = 2
        proof["ingress"].append(proof["ingress"][1])
        self.assertFalse(self.audit(window=proof).gate_passed)

    def test_mismatched_or_draft_request_never_counts(self):
        self.fill_formal_window()
        self.assertTrue(self.audit().gate_passed)
        k = ("L1", sha256(b"second").hexdigest())
        self.ingress[k] = ("9" * 64, 1)
        self.assertIn("missing_or_inconsistent_external_evidence", self.audit().reasons)
        self.change("UPDATE jobs SET capability='lean4:l1-draft' WHERE request_id='second'")
        self.assertEqual(self.audit().compared_jobs, 2999)
        self.assertFalse(self.drain().ready_to_switch)

    def test_empty_ledger_or_activity_after_drain_snapshot(self):
        self.assertFalse(self.drain(sampled_at_ms=self.now - 1).ready_to_switch)
        self.change("DELETE FROM submissions")
        self.change("DELETE FROM jobs")
        self.assertFalse(self.audit().gate_passed)
        self.assertFalse(self.drain().ready_to_switch)

    def test_same_second_does_not_prove_a_window(self):
        self.change(f"UPDATE jobs SET at_ms={self.now}")
        self.change(f"UPDATE submissions SET at_ms={self.now}")
        report = self.audit()
        self.assertFalse(report.gate_passed)
        self.assertEqual(report.compared_jobs, 3)
        self.assertIn("insufficient_journal_span", report.reasons)

    def test_earlier_rows_cannot_be_sliced_away(self):
        self.change(f"UPDATE submissions SET at_ms={self.start - 1} WHERE id=1")
        self.assertIn("journal_outside_observation", self.audit().reasons)
        self.change(f"UPDATE submissions SET at_ms={self.start} WHERE id=1")
        self.change(f"UPDATE jobs SET at_ms={self.start - 1} WHERE lane='L1' AND request_id='same'")
        self.assertIn("journal_outside_observation", self.audit().reasons)

    def test_both_timeouts_neither_count_nor_drain(self):
        self.change("UPDATE jobs SET primary_verdict='fault:timeout',candidate_verdict='fault:timeout'")
        report = self.audit()
        self.assertFalse(report.gate_passed)
        self.assertEqual(report.compared_jobs, 0)
        self.assertFalse(self.drain().ready_to_switch)

    def test_disagreeing_replay_blocks_clean_jobs(self):
        self.change("""UPDATE submissions SET candidate_status=409, candidate_code='request_conflict',
                     class='divergence', kind='candidate_refuses_request' WHERE primary_code='replayed'""")
        report = self.audit()
        self.assertFalse(report.gate_passed)
        self.assertEqual(report.submission_gaps, 1)
        self.assertEqual(report.divergences, 1)
        self.assertEqual(report.compared_jobs, 3)
        self.assertFalse(self.drain().ready_to_switch)

    def test_both_sides_must_finish(self):
        for side in ("candidate_verdict", "primary_verdict"):
            with self.subTest(side=side):
                self.change(f"UPDATE jobs SET {side}=NULL, class=NULL, kind=NULL WHERE request_id='second'")
                self.assertEqual(self.audit().inflight_unsettled, 1)
                self.assertFalse(self.audit().gate_passed)
                self.assertEqual(self.drain().shadow_inflight_jobs, 1)
                self.assertFalse(self.drain().ready_to_switch)
                self.change(f"""UPDATE jobs SET {side}='rejected', class='match', kind='verdict'
                                WHERE request_id='second'""")

    def test_soundness_and_plan_unavailable_are_blockers(self):
        self.change("""UPDATE jobs SET class='divergence', kind='candidate_accepts',
                       candidate_verdict='passed' WHERE request_id='second'""")
        report = self.audit()
        self.assertFalse(report.gate_passed)
        self.assertEqual(report.soundness_critical_divergences, 1)
        self.assertEqual(report.compared_jobs, 2)
        self.change("""UPDATE jobs SET class='inconclusive',kind='not_mirrored',followed=0,
                       candidate_verdict=NULL WHERE request_id='second'""")
        self.change("""UPDATE submissions SET class='inconclusive',kind='plan_unavailable'
                       WHERE request_id='second'""")
        report = self.audit()
        self.assertEqual(report.plan_unavailable_inconclusive, 1)
        self.assertEqual(report.other_inconclusive, 0)
        self.assertFalse(report.gate_passed)
        self.assertFalse(self.drain().ready_to_switch)

    def test_outgoing_metrics_are_not_optional_or_coerced(self):
        for key in self.empty:
            stats = self.empty.copy()
            del stats[key]
            with self.subTest(missing=key):
                self.assertFalse(check_d12_drain_ready(
                    stats, shadow_db_path=self.path, now_ms=self.now).ready_to_switch)
        for key in ("queued_jobs", "leased_jobs", "busy_slots", "active_leases",
                    "pending_quarantine_notices"):
            for value in [2, False, -1, "0", 0.0, None]:
                with self.subTest(key=key, value=value):
                    self.assertFalse(self.drain(**{key: value}).ready_to_switch)
        self.assertFalse(self.drain(dispatch_stopped=False).ready_to_switch)
        self.assertFalse(self.drain(sampled_at_ms=self.now + 1).ready_to_switch)
        stale = self.drain(sampled_at_ms=self.now - 60_001)
        self.assertFalse(stale.ready_to_switch)
        self.assertIsNone(stale.outgoing_queued_jobs)
        self.assertFalse(check_d12_drain_ready(self.empty, now_ms=self.now).ready_to_switch)

    def test_unknown_corrupt_lost_and_unlinked_evidence(self):
        for sql in [
            "UPDATE lost SET count=1",
            "DELETE FROM lost",
            "UPDATE jobs SET followed=0",
            "UPDATE jobs SET class='expected',kind='primary_undecided'",
            "UPDATE jobs SET class='unexpected'",
            "DELETE FROM submissions WHERE lane='AXIOMS'",
            "UPDATE submissions SET class=NULL",
            "UPDATE submissions SET request_id='orphan' WHERE id=1",
            "UPDATE submissions SET kind='refused'",
            "UPDATE submissions SET primary_status=403",
            "DROP TABLE lost",
            "DROP TABLE jobs",
            "DROP TABLE submissions",
        ]:
            with self.subTest(sql=sql):
                restore = '\n'.join(self.db.iterdump())
                self.change(sql)
                report = self.audit()
                self.assertFalse(report.gate_passed)
                self.assertTrue(any(not r.startswith("insufficient_compared_jobs") for r in report.reasons))
                self.assertFalse(self.drain().ready_to_switch)
                self.db.executescript("DROP TABLE IF EXISTS jobs; DROP TABLE IF EXISTS submissions;"
                                      "DROP TABLE IF EXISTS lost;" + restore)

    def test_missing_and_corrupt_db_are_unknown_and_never_created(self):
        bad = self.path.parent / "invalid.db"
        bad.write_bytes(b"not a sqlite journal")
        for path in (bad, self.path.parent / "missing.db"):
            report = audit_shadow_window(path, min_compared=3, evidence=self.metrics, now_ms=self.now)
            self.assertFalse(report.gate_passed)
            self.assertIsNone(report.lost_observations)
            drain = check_d12_drain_ready(self.empty, shadow_db_path=path, now_ms=self.now)
            self.assertFalse(drain.ready_to_switch)
            self.assertIsNone(drain.shadow_inflight_jobs)
        self.assertFalse((self.path.parent / "missing.db").exists())


class CeremonyTests(unittest.TestCase):
    def test_ceremony_enforces_strictly_disjoint_multiparty_keys(self) -> None:
        good = CeremonySpec(
            update_root_pubkeys=(_hex_key(1), _hex_key(2), _hex_key(3)),
            update_root_threshold=2,
            update_release_pubkeys=(_hex_key(4), _hex_key(5)),
            update_release_threshold=2,
            pack_base_pubkeys=(_hex_key(6), _hex_key(7), _hex_key(8)),
            pack_base_threshold=2,
            pack_extension_pubkeys=(_hex_key(9), _hex_key(10)),
            pack_extension_threshold=2,
        )
        plan = build_ceremony_plan(good)
        self.assertIn("update-root.draft", plan.update_root_draft_cmd)
        self.assertIn("pack-root.draft", plan.pack_root_draft_cmd)

        overlapping = CeremonySpec(
            update_root_pubkeys=(_hex_key(1), _hex_key(2)),
            update_root_threshold=2,
            update_release_pubkeys=(_hex_key(3), _hex_key(4)),
            update_release_threshold=2,
            pack_base_pubkeys=(_hex_key(1), _hex_key(5)),  # Reuses key 1 across update & pack!
            pack_base_threshold=2,
        )
        with self.assertRaisesRegex(ValueError, "strictly disjoint"):
            build_ceremony_plan(overlapping)


if __name__ == "__main__":
    unittest.main()

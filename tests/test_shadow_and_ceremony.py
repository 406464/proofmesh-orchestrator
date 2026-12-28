from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from proofmesh_orchestrator.ceremony import CeremonySpec, build_ceremony_plan
from proofmesh_orchestrator.cutover import audit_shadow_window, check_d12_drain_ready


def _hex_key(byte_val: int) -> str:
    return f"{byte_val:02x}" * 32


class ShadowAndCeremonyTests(unittest.TestCase):
    def _create_shadow_db(self, db_path: Path, *, now_ms: int) -> sqlite3.Connection:
        conn = sqlite3.connect(str(db_path))
        conn.executescript(
            """
            CREATE TABLE submissions (
                id INTEGER PRIMARY KEY,
                lane TEXT NOT NULL,
                kind TEXT NOT NULL,
                at_ms INTEGER NOT NULL
            );
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY,
                lane TEXT NOT NULL,
                class TEXT,
                kind TEXT,
                primary_verdict TEXT,
                candidate_verdict TEXT,
                at_ms INTEGER NOT NULL
            );
            CREATE TABLE lost (
                kind TEXT PRIMARY KEY,
                count INTEGER NOT NULL
            );
            """
        )
        # Old divergence 100 hours ago (outside 72h window)
        old_ms = now_ms - 100 * 3600 * 1000
        conn.execute(
            "INSERT INTO jobs (lane, class, kind, primary_verdict, candidate_verdict, at_ms) VALUES ('L1', 'divergence', 'candidate_accepts', 'failed', 'passed', ?)",
            (old_ms,),
        )
        # 10 matched jobs inside 72h window + 2 benign plan_unavailable
        recent_ms = now_ms - 2 * 3600 * 1000
        for _ in range(10):
            conn.execute(
                "INSERT INTO jobs (lane, class, kind, primary_verdict, candidate_verdict, at_ms) VALUES ('L1', 'match', 'verdict', 'passed', 'passed', ?)",
                (recent_ms,),
            )
        for _ in range(2):
            conn.execute("INSERT INTO submissions (lane, kind, at_ms) VALUES ('L1', 'plan_unavailable', ?)", (recent_ms,))
            conn.execute(
                "INSERT INTO jobs (lane, class, kind, primary_verdict, candidate_verdict, at_ms) VALUES ('L1', 'inconclusive', 'not_mirrored', 'passed', NULL, ?)",
                (recent_ms,),
            )
        conn.commit()
        return conn

    def test_shadow_72h_window_and_quarantine_notice_gate(self) -> None:
        now_ms = 1_800_000_000_000
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "shadow.db"
            conn = self._create_shadow_db(db_path, now_ms=now_ms)
            conn.close()

            passed = audit_shadow_window(
                db_path,
                window_hours=72.0,
                min_compared=10,
                pending_quarantine_notices=0,
                now_ms=now_ms,
            )
            self.assertTrue(passed.gate_passed, passed.reasons)
            self.assertEqual(passed.compared_jobs, 10)
            self.assertEqual(passed.plan_unavailable_inconclusive, 2)
            self.assertEqual(passed.other_inconclusive, 0)

            blocked_notices = audit_shadow_window(
                db_path,
                window_hours=72.0,
                min_compared=10,
                pending_quarantine_notices=3,
                now_ms=now_ms,
            )
            self.assertFalse(blocked_notices.gate_passed)
            self.assertIn("pending_quarantine_notices=3_would_demote_members", blocked_notices.reasons)

            # Inject recent soundness divergence -> must block immediately
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "INSERT INTO jobs (lane, class, kind, primary_verdict, candidate_verdict, at_ms) VALUES ('L1', 'divergence', 'candidate_accepts', 'rejected', 'passed', ?)",
                (now_ms - 1000,),
            )
            conn.commit()
            conn.close()

            diverged = audit_shadow_window(db_path, window_hours=72.0, min_compared=10, now_ms=now_ms)
            self.assertFalse(diverged.gate_passed)
            self.assertEqual(diverged.soundness_critical_divergences, 1)

    def test_d12_drain_readiness(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "shadow.db"
            conn = self._create_shadow_db(db_path, now_ms=1_800_000_000_000)
            conn.close()

            not_ready = check_d12_drain_ready(
                {"queued_jobs": 0, "leased_jobs": 1, "busy_slots": 1},
                shadow_db_path=db_path,
            )
            self.assertFalse(not_ready.ready_to_switch)

            ready = check_d12_drain_ready(
                {"queued_jobs": 0, "leased_jobs": 0, "busy_slots": 0},
                shadow_db_path=db_path,
            )
            self.assertTrue(ready.ready_to_switch)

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

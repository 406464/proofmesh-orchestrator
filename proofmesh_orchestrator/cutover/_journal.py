# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Aggregate a dedicated pmev-shadow journal without exporting request data."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
import re
import sqlite3
import time


@dataclass
class Journal:
    lost: int
    jobs: dict[str, int] = field(default_factory=dict)
    decisions: dict[str, int] = field(default_factory=dict)
    submissions: dict[str, int] = field(default_factory=dict)
    unique: dict[str, int] = field(default_factory=dict)
    submission_gaps: int = 0
    pending: int = 0
    divergences: int = 0
    critical: int = 0
    expected: int = 0
    plan_unavailable: int = 0
    inconclusive: int = 0
    first_job_ms: int | None = None
    first_ms: int | None = None
    last_ms: int | None = None

    def blockers(self) -> list[str]:
        reasons = []
        if not self.jobs or not self.submissions:
            reasons.append("shadow_journal_empty")
        if self.lost:
            reasons.append(f"shadow_observations_lost={self.lost}")
        if self.submission_gaps:
            reasons.append(f"submission_gaps={self.submission_gaps}")
        if self.divergences:
            reasons.append(f"divergences={self.divergences}(soundness_critical={self.critical})")
        if self.pending:
            reasons.append(f"shadow_inflight_jobs={self.pending}")
        if self.jobs != self.decisions:
            reasons.append("jobs_without_matching_decisions")
        if self.jobs != self.unique:
            reasons.append("submission_job_mismatch")
        return reasons


def valid_lane(name: object) -> bool:
    # Only these names are accepted by ShadowConfig. Never print malformed labels.
    return isinstance(name, str) and re.fullmatch(r"[A-Z0-9_]{1,32}", name) is not None


# Same decision and acknowledgement rules as PMEV PR #26, audit_m7.py.
# CASE ... ELSE also catches SQL NULL. A replay remains a separate submission.
_SUBMISSIONS = """
    SELECT s.lane, count(*) AS total, count(DISTINCT s.request_id) AS unique_ids,
           min(s.at_ms) AS first_ms, max(s.at_ms) AS last_ms,
           count(*) FILTER (WHERE s.class='divergence') AS diverged,
           count(*) FILTER (WHERE s.kind='plan_unavailable') AS plan_missing,
           count(DISTINCT CASE WHEN s.kind='plan_unavailable' AND j.class='inconclusive'
                          THEN s.request_id END) AS plan_jobs,
           sum(CASE WHEN j.request_id IS NOT NULL AND s.request_id <> '' AND j.at_ms <= s.at_ms
                    AND s.endpoint IN ('/v1/enqueue-lean', '/v1/enqueue')
                    AND s.primary_status BETWEEN 200 AND 202
                    AND s.candidate_status BETWEEN 200 AND 202
                    AND s.primary_code IN ('enqueued', 'replayed')
                    AND s.candidate_code IN ('enqueued', 'replayed')
                    AND ((s.class='match' AND s.kind='acknowledged'
                          AND s.primary_code=s.candidate_code)
                      OR (s.class='expected' AND s.kind='enqueued_or_replayed'
                          AND s.primary_code<>s.candidate_code))
                    THEN 0 ELSE 1 END) AS gaps
    FROM submissions AS s LEFT JOIN jobs AS j
      ON j.lane=s.lane AND j.request_id=s.request_id
    GROUP BY s.lane
"""

_JOBS = """
    SELECT lane, count(*) AS total, count(DISTINCT request_id) AS unique_ids,
           min(at_ms) AS first_ms, max(at_ms) AS last_ms,
           count(*) FILTER (WHERE followed=1 AND class='match' AND kind='verdict'
               AND primary_verdict IN ('passed', 'rejected')
               AND primary_verdict=candidate_verdict) AS decisions,
           count(*) FILTER (WHERE followed<>1 OR class IS NULL OR kind IS NULL
               OR primary_verdict IS NULL OR candidate_verdict IS NULL) AS pending,
           count(*) FILTER (WHERE class='expected') AS expected,
           count(*) FILTER (WHERE class='divergence') AS diverged,
           count(*) FILTER (WHERE class='divergence'
               AND kind IN ('candidate_accepts', 'candidate_lost_job')) AS critical,
           count(*) FILTER (WHERE class='inconclusive') AS inconclusive
    FROM jobs GROUP BY lane
"""


def read_journal(path: Path | None, now_ms: int) -> Journal:
    """One bounded read transaction. An unreadable or incompatible journal is unknown."""
    if not isinstance(path, (str, Path)) or not Path(path).is_file():
        raise ValueError("missing journal")
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        deadline = time.monotonic() + 2
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 10_000)
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('lost','jobs','submissions')"
        )}
        if len(tables) != 3:
            raise ValueError("incomplete shadow database")
        counters = db.execute("SELECT id, count FROM lost LIMIT 2").fetchall()
        if (len(counters) != 1 or counters[0][0] != 1 or
                type(counters[0][1]) is not int or counters[0][1] < 0):
            raise ValueError("invalid lost counter")
        journal = Journal(lost=counters[0][1])
        for row in db.execute(_JOBS):
            lane = row["lane"]
            if (not valid_lane(lane) or row["total"] != row["unique_ids"]
                    or not 0 < row["first_ms"] <= row["last_ms"] <= now_ms):
                raise ValueError("invalid job metadata")
            first = row["first_ms"]
            journal.first_job_ms = min(journal.first_job_ms or first, first)
            journal.jobs[lane] = row["total"]
            journal.decisions[lane] = row["decisions"]
            journal.pending += row["pending"]
            journal.divergences += row["diverged"]
            journal.critical += row["critical"]
            journal.expected += row["expected"]
            journal.inconclusive += row["inconclusive"]
        for row in db.execute(_SUBMISSIONS):
            lane = row["lane"]
            first, last = row["first_ms"], row["last_ms"]
            if not valid_lane(lane) or not 0 < first <= last <= now_ms:
                raise ValueError("invalid submission metadata")
            journal.submissions[lane] = row["total"]
            journal.unique[lane] = row["unique_ids"]
            journal.first_ms = min(journal.first_ms or first, first)
            journal.last_ms = max(journal.last_ms or last, last)
            journal.submission_gaps += row["gaps"]
            journal.divergences += row["diverged"]
            journal.plan_unavailable += row["plan_missing"]
            journal.inconclusive -= row["plan_jobs"]
    return journal

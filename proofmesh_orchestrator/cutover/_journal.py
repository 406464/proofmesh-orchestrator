# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Aggregate a dedicated pmev-shadow journal without exporting request data."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from hashlib import sha256
from dataclasses import dataclass, field
from pathlib import Path
import re
import sqlite3
import time

from ..store import open_readonly_sqlite


@dataclass
class Journal:
    lost: int
    jobs: dict[str, int] = field(default_factory=dict)
    decisions: dict[str, int] = field(default_factory=dict)
    submissions: dict[str, int] = field(default_factory=dict)
    unique: dict[str, int] = field(default_factory=dict)
    submission_gaps: int = 0
    pending: int = 0
    unknown: int = 0
    # Internal comparison only. Do not print, serialize or infer Host input from these.
    bindings: dict[tuple[str, str], tuple[str, int]] = field(default_factory=dict, repr=False)
    divergences: int = 0
    critical: int = 0
    expected: int = 0
    plan_unavailable: int = 0
    inconclusive: int = 0
    first_job_ms: int | None = None
    first_ms: int | None = None
    last_ms: int | None = None

    @property
    def closed_uncompared(self) -> int:
        return self.inconclusive + self.plan_unavailable + self.expected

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
        if self.closed_uncompared:
            reasons.append(f"closed_uncompared_jobs={self.closed_uncompared}")
        if self.unknown:
            reasons.append(f"unknown_shadow_jobs={self.unknown}")
        if self.jobs != self.decisions:
            reasons.append("jobs_without_matching_decisions")
        if self.jobs != self.unique:
            reasons.append("submission_job_mismatch")
        return reasons


def valid_lane(name: object) -> bool:
    # Only these names are accepted by ShadowConfig. Never print malformed labels.
    return isinstance(name, str) and re.fullmatch(r"[A-Z0-9_]{1,32}", name) is not None


def _number(n) -> bool:
    return type(n) is int and 0 <= n < 2**63


def _hex(value) -> bool:
    return type(value) is str and re.fullmatch("[a-f0-9]{64}", value) is not None and value != "0" * 64


def _key(row):
    name = row["request_id"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9:_.-]{1,128}", name):
        raise ValueError("invalid identifier")
    if not valid_lane(row["lane"]):
        raise ValueError("invalid lane")
    return row["lane"], sha256(name.encode("ascii")).hexdigest()


def _lost(conn) -> int:
    rows = conn.execute("SELECT id,count FROM lost LIMIT 2").fetchall()
    if len(rows) != 1 or not _number(rows[0]["id"]) or rows[0]["id"] != 1 or not _number(rows[0]["count"]):
        raise ValueError("missing or invalid loss counter")
    return rows[0]["count"]


def _tables(conn):
    names = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name IN ('jobs','submissions','lost')"
    )}
    required = {
        "jobs": {"lane", "request_id", "request_sha256", "capability", "followed", "class",
                 "kind", "primary_verdict", "candidate_verdict", "at_ms"},
        "submissions": {"lane", "request_id", "endpoint", "primary_status", "primary_code",
                        "candidate_status", "candidate_code", "class", "kind", "at_ms"},
        "lost": {"id", "count"},
    }
    if names != required.keys() or any(
        not columns <= {r["name"] for r in conn.execute(f"PRAGMA table_info({name})")}
        for name, columns in required.items()
    ):
        raise ValueError("not a complete shadow journal")


def _snapshot(path: Path, cutoff_ms: int, now_ms: int):
    # Read one coherent, short-lived snapshot. Release the external WAL before processing.
    with closing(open_readonly_sqlite(path)) as conn:
        deadline = time.monotonic() + 3
        conn.set_progress_handler(lambda: time.monotonic() > deadline, 10000)
        conn.execute("BEGIN")
        _tables(conn)
        lost = _lost(conn)
        for table in ("jobs", "submissions"):
            if conn.execute(
                f"SELECT 1 FROM {table} WHERE typeof(at_ms)!='integer' OR at_ms<=0 OR at_ms>? LIMIT 1",
                (now_ms,),
            ).fetchone():
                raise ValueError("invalid event time")
        jobs = conn.execute(
            "SELECT lane,request_id,request_sha256,capability,followed,class,kind,"
            "primary_verdict,candidate_verdict,at_ms FROM jobs WHERE at_ms BETWEEN ? AND ? LIMIT 100001",
            (cutoff_ms, now_ms),
        ).fetchall()
        submissions = conn.execute(
            "SELECT lane,request_id,class,kind,endpoint,primary_status,primary_code,"
            "candidate_status,candidate_code,at_ms FROM submissions WHERE at_ms BETWEEN ? AND ? LIMIT 500001",
            (cutoff_ms, now_ms),
        ).fetchall()
        if len(jobs) > 100000 or len(submissions) > 500000:
            raise ValueError("snapshot exceeds bounded audit size")
    return lost, jobs, submissions


def _acknowledged(row):
    codes = (row["primary_code"], row["candidate_code"])
    return (row["endpoint"] in ("/v1/enqueue", "/v1/enqueue-lean")
            and all(_number(row[key]) and 200 <= row[key] <= 202
                    for key in ("primary_status", "candidate_status"))
            and all(code in ("enqueued", "replayed") for code in codes)
            and (row["class"], row["kind"]) == (
                ("match", "acknowledged") if codes[0] == codes[1] else ("expected", "enqueued_or_replayed")
            ))


FORMAL_CAPABILITIES = frozenset({
    "lean4:l1", "lean4:l1-glue", "lean4:axioms", "lean4:module-build",
    "lean4:l2", "lean4:certificate",
})


def read_journal(path: Path | None, now_ms: int, *, start_ms: int = 0) -> Journal:
    """Only a short database read. Aggregate and hash after releasing the WAL."""
    if path is None:
        raise ValueError("missing journal")
    lost, jobs, submissions = _snapshot(Path(path), start_ms, now_ms)
    report = Journal(lost=lost)
    attempts = Counter()
    plans = set()
    created = {_key(job): job["at_ms"] for job in jobs}
    by_lane = Counter()
    for sub in submissions:
        key = _key(sub)
        attempts[key] += 1
        by_lane[key[0]] += 1
        at = sub["at_ms"]
        if sub["kind"] == "plan_unavailable":
            plans.add(key)
        if key not in created or created[key] > at or not _acknowledged(sub):
            report.submission_gaps += 1
        if sub["class"] == "divergence":
            report.divergences += 1

    report.submissions = dict(by_lane)
    report.unique = dict(Counter(lane for lane, _ in attempts))
    report.first_ms = min((s["at_ms"] for s in submissions), default=None)
    report.last_ms = max((s["at_ms"] for s in submissions), default=None)
    report.first_job_ms = min((j["at_ms"] for j in jobs), default=None)
    fingerprints = set()
    for job in jobs:
        key = _key(job)
        lane, _ = key
        fp = job["request_sha256"]
        if not _hex(fp) or key in report.bindings or (lane, fp) in fingerprints:
            raise ValueError("duplicate or invalid request binding")
        fingerprints.add((lane, fp))
        report.bindings[key] = (fp, attempts[key])
        report.jobs[lane] = report.jobs.get(lane, 0) + 1
        report.decisions.setdefault(lane, 0)
        cls, kind = job["class"], job["kind"]
        # PMEV closes timeouts and unmirrored jobs. A missing verdict does not
        # reopen a closed row. Notifications and outstanding leases are separate.
        if cls is None:
            report.pending += 1
        elif cls == "divergence":
            report.divergences += 1
            report.critical += kind in ("candidate_accepts", "candidate_lost_job")
        elif cls == "inconclusive" and kind:
            if kind == "plan_unavailable" or (kind == "not_mirrored" and key in plans):
                report.plan_unavailable += 1
            else:
                report.inconclusive += 1
        elif cls == "expected" and kind:
            report.expected += 1
        elif (cls == "match" and kind == "verdict" and _number(job["followed"])
              and job["followed"] == 1 and job["capability"] in FORMAL_CAPABILITIES
              and job["primary_verdict"] in ("passed", "rejected")
              and job["primary_verdict"] == job["candidate_verdict"]):
            report.decisions[lane] += 1
        else:
            report.unknown += 1
    return report

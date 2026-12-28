"""Read-only M7 `shadow.db` 72-hour window auditor and D12 zero-404 queue-drain gate."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import time
from typing import Any

from ..store import open_readonly_sqlite


@dataclass(frozen=True)
class ShadowAuditReport:
    gate_passed: bool
    reasons: tuple[str, ...]
    window_hours: float
    min_compared_required: int
    total_jobs_in_window: int
    compared_jobs: int
    matched_verdicts: int
    expected_differences: int
    divergences: int
    soundness_critical_divergences: int
    plan_unavailable_inconclusive: int
    other_inconclusive: int
    inflight_unsettled: int
    lost_observations: int
    pending_quarantine_notices: int
    per_lane_compared: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DrainReadiness:
    ready_to_switch: bool
    reasons: tuple[str, ...]
    outgoing_queued_jobs: int
    outgoing_leased_jobs: int
    outgoing_busy_slots: int
    shadow_inflight_jobs: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def audit_shadow_window(
    shadow_db_path: Path,
    *,
    window_hours: float = 72.0,
    min_compared: int = 1000,
    max_other_inconclusive_ratio: float = 0.02,
    pending_quarantine_notices: int = 0,
    require_quarantine_outbox_clean: bool = True,
    now_ms: int | None = None,
) -> ShadowAuditReport:
    """Audit `pmev-shadow` SQLite journal (`shadow.db`) over a continuous time window.

    Fills four production gaps beyond `pmev-shadow report`:
    1. Time-window slicing (`window_hours`, default 72h).
    2. Enforces `lost_observations == 0`.
    3. Separates expected same-host `plan_unavailable` races from actionable candidate faults.
    4. Blocks disabling `PM_VERIFY_HOLD_QUARANTINE_NOTICES=1` while `pending_quarantine_notices > 0`.
    """
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - int(window_hours * 3600 * 1000)

    conn = open_readonly_sqlite(shadow_db_path)
    try:
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        if "jobs" not in tables:
            raise RuntimeError(f"{shadow_db_path} is missing pmev-shadow `jobs` table")

        lost_count = 0
        if "lost" in tables:
            row = conn.execute("SELECT COALESCE( SUM(count), 0 ) AS c FROM lost").fetchone()
            lost_count = int(row["c"]) if row else 0

        # Detect timestamp column name (`created_at_ms` or `at_ms`) gracefully
        job_cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        ts_col = "at_ms" if "at_ms" in job_cols else ("created_at_ms" if "created_at_ms" in job_cols else None)
        where_clause = f"WHERE {ts_col} >= ?" if ts_col else ""
        params = (cutoff_ms,) if ts_col else ()

        rows = conn.execute(
            f"SELECT lane, class, kind, primary_verdict, candidate_verdict FROM jobs {where_clause}",
            params,
        ).fetchall()

        plan_unavail_subs = 0
        if "submissions" in tables:
            sub_cols = {r["name"] for r in conn.execute("PRAGMA table_info(submissions)").fetchall()}
            sub_ts = "at_ms" if "at_ms" in sub_cols else None
            sub_where = "WHERE kind = 'plan_unavailable'" + (f" AND {sub_ts} >= ?" if sub_ts else "")
            sub_params = (cutoff_ms,) if sub_ts else ()
            plan_unavail_subs = int(
                conn.execute(f"SELECT COUNT(*) AS c FROM submissions {sub_where}", sub_params).fetchone()["c"]
            )
    finally:
        conn.close()

    total = len(rows)
    matched = 0
    expected = 0
    divergences = 0
    soundness_crit = 0
    plan_unavail = 0
    other_inconc = 0
    inflight = 0
    per_lane: dict[str, int] = {}

    for r in rows:
        lane = r["lane"] or "default"
        cls = r["class"]
        kind = r["kind"] or ""
        if cls is None:
            inflight += 1
        elif cls == "match":
            matched += 1
            per_lane[lane] = per_lane.get(lane, 0) + 1
        elif cls == "expected":
            expected += 1
            per_lane[lane] = per_lane.get(lane, 0) + 1
        elif cls == "divergence":
            divergences += 1
            per_lane[lane] = per_lane.get(lane, 0) + 1
            if kind in ("candidate_accepts", "candidate_lost_job"):
                soundness_crit += 1
        elif cls == "inconclusive":
            if kind in ("plan_unavailable", "not_mirrored") and plan_unavail_subs > plan_unavail:
                plan_unavail += 1
            elif kind == "plan_unavailable":
                plan_unavail += 1
            else:
                other_inconc += 1

    compared = matched + expected + divergences
    reasons: list[str] = []
    if lost_count > 0:
        reasons.append(f"shadow_observations_lost={lost_count}")
    if divergences > 0:
        reasons.append(f"divergences={divergences}(soundness_critical={soundness_crit})")
    if compared < min_compared:
        reasons.append(f"insufficient_compared_jobs={compared}<{min_compared}")
    denom = max(1, compared + other_inconc)
    if (other_inconc / denom) > max_other_inconclusive_ratio:
        reasons.append(f"excessive_non_plan_inconclusive={other_inconc}/{denom}")
    if require_quarantine_outbox_clean and pending_quarantine_notices > 0:
        reasons.append(f"pending_quarantine_notices={pending_quarantine_notices}_would_demote_members")

    return ShadowAuditReport(
        gate_passed=(len(reasons) == 0),
        reasons=tuple(reasons),
        window_hours=window_hours,
        min_compared_required=min_compared,
        total_jobs_in_window=total,
        compared_jobs=compared,
        matched_verdicts=matched,
        expected_differences=expected,
        divergences=divergences,
        soundness_critical_divergences=soundness_crit,
        plan_unavailable_inconclusive=plan_unavail,
        other_inconclusive=other_inconc,
        inflight_unsettled=inflight,
        lost_observations=lost_count,
        pending_quarantine_notices=pending_quarantine_notices,
        per_lane_compared=per_lane,
    )


def check_d12_drain_ready(
    outgoing_stats: dict[str, Any],
    *,
    shadow_db_path: Path | None = None,
) -> DrainReadiness:
    """Verify D12 zero-404 drain conditions before flipping `PM_VERIFY_URL` (cutover or rollback)."""
    queued = int(outgoing_stats.get("queued_jobs") or 0)
    leased = int(outgoing_stats.get("leased_jobs") or 0)
    busy = int(outgoing_stats.get("busy_slots") or 0)
    shadow_inflight = 0

    if shadow_db_path is not None and shadow_db_path.is_file():
        conn = open_readonly_sqlite(shadow_db_path)
        try:
            row = conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE primary_verdict IS NULL AND class IS NULL").fetchone()
            shadow_inflight = int(row["c"]) if row else 0
        finally:
            conn.close()

    reasons: list[str] = []
    if queued > 0:
        reasons.append(f"outgoing_queued_jobs={queued}")
    if leased > 0:
        reasons.append(f"outgoing_leased_jobs={leased}")
    if busy > 0:
        reasons.append(f"outgoing_busy_slots={busy}")
    if shadow_inflight > 0:
        reasons.append(f"shadow_inflight_jobs={shadow_inflight}")

    return DrainReadiness(
        ready_to_switch=(len(reasons) == 0),
        reasons=tuple(reasons),
        outgoing_queued_jobs=queued,
        outgoing_leased_jobs=leased,
        outgoing_busy_slots=busy,
        shadow_inflight_jobs=shadow_inflight,
    )

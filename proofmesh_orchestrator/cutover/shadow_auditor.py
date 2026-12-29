# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Fail-closed M7 observation and D12 drain checks. No routing side effects."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
from pathlib import Path
import sqlite3
import time
from typing import Any

from ._journal import Journal, _hex, _number as _valid_number, read_journal, valid_lane

MAX_SAMPLE_AGE_MS = 60_000
MIN_WINDOW_HOURS = 72
MIN_FORMAL_JOBS = 3000


@dataclass(frozen=True)
class ShadowAuditReport:
    gate_passed: bool
    reasons: tuple[str, ...]
    window_hours: float | None
    min_compared_required: int | None
    total_jobs_in_window: int | None
    compared_jobs: int | None
    matched_verdicts: int | None
    expected_differences: int | None
    divergences: int | None
    soundness_critical_divergences: int | None
    plan_unavailable_inconclusive: int | None
    other_inconclusive: int | None
    inflight_unsettled: int | None
    unknown_shadow_jobs: int | None
    lost_observations: int | None
    pending_quarantine_notices: int | None
    per_lane_compared: dict[str, int]
    per_lane_submissions: dict[str, int]
    per_lane_jobs: dict[str, int]
    submission_gaps: int | None
    observation_duration_ms: int | None
    submission_span_ms: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DrainReadiness:
    ready_to_switch: bool
    reasons: tuple[str, ...]
    outgoing_queued_jobs: int | None
    outgoing_leased_jobs: int | None
    outgoing_busy_slots: int | None
    shadow_inflight_jobs: int | None
    closed_uncompared_jobs: int | None
    unknown_shadow_jobs: int | None
    outgoing_drained: bool | None
    active_leases: int | None
    pending_quarantine_notices: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WindowEvidence:
    """Separate client and operator records. Never include these fields in public reports."""

    start_ms: int
    end_ms: int
    uninterrupted: bool
    # (lane, SHA-256 of request ID) -> (relay Request fingerprint, number of sends)
    ingress: dict[tuple[str, str], tuple[str, int]] = field(repr=False)
    protocol_errors: int
    candidate_notifications: int
    verified_receipt_pairs: int
    old_history_reverified: bool
    rollback_ms: int

    @classmethod
    def from_json(cls, data: dict) -> WindowEvidence:
        """Parse a closed-window record. Replays increment sends, not unique IDs."""
        rows = data.get("ingress")
        if not isinstance(rows, list) or len(rows) > 100_000:
            raise ValueError("invalid ingress")
        index = {}
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"lane", "id_hash", "request_sha256", "sends"}:
                raise ValueError("invalid ingress row")
            key = (row["lane"], row["id_hash"])
            if not valid_lane(key[0]) or not _hex(key[1]) or not _hex(row["request_sha256"]):
                raise ValueError("invalid ingress key")
            if key in index or not _count(row["sends"]):
                raise ValueError("duplicate or invalid send count")
            index[key] = (row["request_sha256"], row["sends"])
        return cls(**(data | {"ingress": index}))


def _evidence_ok(evidence, start, end, observed):
    if not isinstance(evidence, WindowEvidence) or not observed:
        return False
    if not (evidence.uninterrupted is True and evidence.old_history_reverified is True
            and _valid_number(evidence.start_ms) and _valid_number(evidence.end_ms)
            and evidence.start_ms == start and evidence.end_ms == end
            and _valid_number(evidence.rollback_ms) and evidence.rollback_ms > 0
            and _valid_number(evidence.protocol_errors) and evidence.protocol_errors == 0
            and _valid_number(evidence.candidate_notifications) and evidence.candidate_notifications == 0
            and _valid_number(evidence.verified_receipt_pairs) and evidence.verified_receipt_pairs == len(observed)
            and type(evidence.ingress) is dict and evidence.ingress == observed):
        return False
    return all(_valid_number(count) and count > 0 for _, count in evidence.ingress.values())


def _count(value: object) -> int | None:
    # bool, strings and floats must never become integer zero through coercion.
    return value if type(value) is int and 0 <= value < 2**63 else None


def _now(now_ms: int | None) -> int:
    return time.time_ns() // 1_000_000 if now_ms is None else _count(now_ms) or 0


def _fresh(value: object, now: int) -> bool:
    timestamp = _count(value)
    return bool(timestamp and 0 <= now - timestamp <= MAX_SAMPLE_AGE_MS)


def _load(path: Path | None, now: int, reasons: list[str], *, start_ms: int = 0) -> Journal | None:
    if not now:
        reasons.append("invalid_clock")
        return None
    try:
        journal = read_journal(path, now, start_ms=start_ms)
    except (OSError, RuntimeError, sqlite3.Error, TypeError, ValueError):
        # Do not propagate file paths, SQLite errors or untrusted lane labels.
        reasons.append("shadow_journal_unknown")
        return None
    reasons.extend(journal.blockers())
    return journal


def _host_counts(raw: object) -> dict[str, tuple[int, int]] | None:
    if not isinstance(raw, dict) or not raw:
        return None
    counts = {}
    for lane, pair in raw.items():
        if not valid_lane(lane) or not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        requests, unique = map(_count, pair)
        if not requests or not unique or requests < unique:
            return None
        counts[lane] = (requests, unique)
    return counts


def audit_shadow_window(
    shadow_db_path: Path,
    *,
    window_hours: float = 72.0,
    min_compared: int = 3000,
    max_other_inconclusive_ratio: float = 0.0,
    pending_quarantine_notices: int | None = None,
    require_quarantine_outbox_clean: bool = True,
    now_ms: int | None = None,
    evidence: WindowEvidence | dict[str, Any] | None = None,
) -> ShadowAuditReport:
    """Formal M7 only. Never derive entry evidence from the shadow journal.

    WindowEvidence describes a sealed interval (dev API). For a dedicated
    whole journal supply Host metrics and a nested "window" with the same
    evidence. A diagnostic sample has its own non-authorizing API.
    """
    reasons: list[str] = []
    now = _now(now_ms)
    sealed = isinstance(evidence, WindowEvidence)
    metrics = evidence if isinstance(evidence, dict) else {}
    proof = evidence if sealed else metrics.get("window")
    if isinstance(proof, dict):
        try:
            proof = WindowEvidence.from_json(proof)
        except (TypeError, ValueError):
            proof = None
    hours = window_hours if (type(window_hours) in (float, int)
                             and MIN_WINDOW_HOURS <= window_hours <= 1_000_000) else None
    minimum = _count(min_compared)
    if hours is None:
        reasons.append("invalid_window_hours")
    if not minimum or minimum < MIN_FORMAL_JOBS:
        reasons.append("invalid_min_compared")
    if require_quarantine_outbox_clean is not True or max_other_inconclusive_ratio != 0:
        reasons.append("relaxed_safety_check")
    target_ms = math.ceil((hours or MIN_WINDOW_HOURS) * 3_600_000)
    if sealed:
        # Legacy sealed windows have an independent exact time range.
        start, end = now - target_ms, now
        if start <= 0 or now > time.time_ns() // 1_000_000:
            reasons.append("invalid_window_time")
    else:
        start = _count(metrics.get("observation_start_ms"))
        end = _count(metrics.get("observation_end_ms"))
        sampled = _count(metrics.get("sampled_at_ms"))
        if not _fresh(end, now) or not _fresh(sampled, now) or sampled < end:
            reasons.append("observation_stale_or_unknown")
        if _count(metrics.get("interruptions")) != 0:
            reasons.append("observation_interrupted_or_unknown")
    duration = end - start if start and end and 0 < start <= end else None
    if duration is None or duration < target_ms:
        reasons.append("continuous_observation_too_short_or_unknown")
    journal = _load(shadow_db_path, now, reasons, start_ms=max(0, start) if sealed else 0)
    if not journal or not _evidence_ok(proof, start, end, journal.bindings):
        reasons.append("missing_or_inconsistent_external_evidence")
    pending = _count(metrics.get("pending_quarantine_notices", pending_quarantine_notices))
    if pending_quarantine_notices is not None and pending != _count(pending_quarantine_notices):
        reasons.append("conflicting_quarantine_counts")
    if (not sealed and not _fresh(sampled, now)) or pending is None:
        pending = None
        reasons.append("pending_quarantine_notices_unknown")
    elif pending:
        reasons.append(f"pending_quarantine_notices={pending}_would_demote_members")

    host = _host_counts(metrics.get("host_counts"))
    if not sealed and not host:
        reasons.append("host_counts_unknown")
    elif not sealed and journal:
        observed = {lane: (count, journal.unique[lane])
                    for lane, count in journal.submissions.items()}
        if observed != host:
            reasons.append("host_lane_counts_mismatch")
    span = None
    if journal and journal.first_ms is not None and journal.last_ms is not None:
        span = journal.last_ms - journal.first_ms
        earliest = min(journal.first_job_ms or journal.first_ms, journal.first_ms)
        if start and end and (earliest < start or journal.last_ms > end):
            reasons.append("journal_outside_observation")
    if not sealed and (span is None or span < target_ms):
        reasons.append("insufficient_journal_span")
    decisions = sum(journal.decisions.values()) if journal else None
    if minimum and decisions is not None and decisions < minimum:
        reasons.append(f"insufficient_compared_jobs={decisions}<{minimum}")

    return ShadowAuditReport(
        gate_passed=not reasons,
        reasons=tuple(reasons),
        window_hours=hours,
        min_compared_required=minimum,
        total_jobs_in_window=sum(journal.jobs.values()) if journal else None,
        compared_jobs=decisions,
        matched_verdicts=decisions,
        expected_differences=journal.expected if journal else None,
        divergences=journal.divergences if journal else None,
        soundness_critical_divergences=journal.critical if journal else None,
        plan_unavailable_inconclusive=journal.plan_unavailable if journal else None,
        other_inconclusive=journal.inconclusive if journal else None,
        inflight_unsettled=journal.pending if journal else None,
        unknown_shadow_jobs=journal.unknown if journal else None,
        lost_observations=journal.lost if journal else None,
        pending_quarantine_notices=pending,
        per_lane_compared=journal.decisions if journal else {},
        per_lane_submissions=journal.submissions if journal else {},
        per_lane_jobs=journal.jobs if journal else {},
        submission_gaps=journal.submission_gaps if journal else None,
        observation_duration_ms=duration,
        submission_span_ms=span,
    )


def check_d12_drain_ready(
    outgoing_stats: dict[str, Any],
    *,
    shadow_db_path: Path | None = None,
    now_ms: int | None = None,
) -> DrainReadiness:
    """Require a fresh, explicitly stopped and empty producer plus a settled journal.

    D12 verifies the drain only. M7 and approval are separate requirements.
    """
    reasons: list[str] = []
    now = _now(now_ms)
    journal = _load(shadow_db_path, now, reasons)
    stats = outgoing_stats if isinstance(outgoing_stats, dict) else {}
    sampled = _count(stats.get("sampled_at_ms"))
    fresh = _fresh(sampled, now)
    if sampled and journal and journal.last_ms and journal.last_ms > sampled:
        reasons.append("submission_after_drain_sample")
    if not fresh:
        reasons.append("outgoing_metrics_stale_or_unknown")
    if stats.get("dispatch_stopped") is not True:
        reasons.append("outgoing_dispatch_not_stopped_or_unknown")

    def empty(name: str) -> int | None:
        value = _count(stats.get(name)) if fresh else None
        if value is None:
            reasons.append(f"outgoing_{name}_unknown")
        elif value:
            reasons.append(f"outgoing_{name}={value}")
        return value

    queued = empty("queued_jobs")
    leased = empty("leased_jobs")
    busy = empty("busy_slots")
    active = empty("active_leases")
    notices = empty("pending_quarantine_notices")
    # Producer activity, shadow observations and release evidence are independent.
    idle = None
    if fresh and type(stats.get("dispatch_stopped")) is bool and None not in (queued, leased, busy, active):
        idle = stats["dispatch_stopped"] and not any((queued, leased, busy, active))
        if journal and journal.last_ms and journal.last_ms > sampled:
            idle = None
    return DrainReadiness(
        ready_to_switch=not reasons,
        reasons=tuple(reasons),
        outgoing_queued_jobs=queued,
        outgoing_leased_jobs=leased,
        outgoing_busy_slots=busy,
        shadow_inflight_jobs=journal.pending if journal else None,
        closed_uncompared_jobs=journal.closed_uncompared if journal else None,
        unknown_shadow_jobs=journal.unknown if journal else None,
        outgoing_drained=idle,
        active_leases=active,
        pending_quarantine_notices=notices,
    )

def summarize_shadow(shadow_db_path: Path, *, min_compared: int | None = None,
                     now_ms: int | None = None) -> dict[str, Any]:
    """Read current observations, without evaluating a switch or certifying a window."""
    if min_compared is not None and not _count(min_compared):
        raise ValueError("expected a positive comparison target")
    findings: list[str] = []
    journal = _load(shadow_db_path, _now(now_ms), findings)
    count = sum(journal.decisions.values()) if journal else None
    return {
        "scope": "diagnostic",
        "findings": findings,
        "total_jobs": sum(journal.jobs.values()) if journal else None,
        "submissions": sum(journal.submissions.values()) if journal else None,
        "compared_jobs": count,
        "target_met": None if count is None or min_compared is None else count >= min_compared,
        "shadow_inflight_jobs": journal.pending if journal else None,
        "closed_uncompared_jobs": journal.closed_uncompared if journal else None,
        "unknown_shadow_jobs": journal.unknown if journal else None,
        "divergences": journal.divergences if journal else None,
        "submission_gaps": journal.submission_gaps if journal else None,
        "lost_observations": journal.lost if journal else None,
    }

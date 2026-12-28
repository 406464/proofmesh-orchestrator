"""378-layer parallel implication lowering and reverse-dependency cascade invalidation."""

from __future__ import annotations

from .engine import (
    CascadeImpact,
    ImplicationChainPlan,
    compute_cascade_impact,
    lower_chain_to_parallel_implications,
)

__all__ = [
    "CascadeImpact",
    "ImplicationChainPlan",
    "compute_cascade_impact",
    "lower_chain_to_parallel_implications",
]

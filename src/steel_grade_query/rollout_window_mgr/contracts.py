"""Public data contracts for edition rollout state, CAS requests, and safe eval metrics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RolloutStateView:
    """Snapshot of the active smelting dictionary edition and optimistic lock version."""

    active_edition_id: str
    active_edition_hash: str
    canary_edition_id: str | None
    canary_ratio: float
    lock_version: int
    updated_by: str
    updated_at: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_edition_id": self.active_edition_id,
            "active_edition_hash": self.active_edition_hash,
            "canary_edition_id": self.canary_edition_id,
            "canary_ratio": round(self.canary_ratio, 4),
            "lock_version": self.lock_version,
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RolloutSwitchRequest:
    """Optimistic-lock-protected request to switch the active dictionary edition."""

    target_edition_id: str
    expected_version: int
    operator: str = "release-engineer"
    reason: str = "edition rollout switch"
    canary_edition_id: str | None = None
    canary_ratio: float = 0.0


@dataclass(frozen=True)
class RolloutGatePolicy:
    """Release promotion thresholds enforced before switching production traffic."""

    min_eval_queries: int = 3
    max_zero_hit_rate: float = 0.35
    min_mrr: float = 0.45
    max_downgrade_leak_rate: float = 0.0


@dataclass(frozen=True)
class EvalQuerySample:
    """Single query evaluation record comparing predicted grades against relevant grades."""

    query_id: str
    raw_query: str
    predicted_grades: tuple[str, ...]
    relevant_grades: tuple[str, ...]
    intercepted_count: int = 0
    downgrade_leaks: int = 0


@dataclass(frozen=True)
class RolloutEvalReport:
    """Zero-division-safe offline evaluation report for rollout promotion gating."""

    edition_id: str
    total_queries: int
    valid_eval_count: int
    empty_query_count: int
    zero_hit_count: int
    zero_relevant_count: int
    precision_at_k: float
    recall_at_k: float
    mrr: float
    ndcg_at_k: float
    zero_hit_rate: float
    intercept_rate: float
    downgrade_leak_rate: float
    gate_passed: bool
    status: str
    gate_failures: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "total_queries": self.total_queries,
            "valid_eval_count": self.valid_eval_count,
            "empty_query_count": self.empty_query_count,
            "zero_hit_count": self.zero_hit_count,
            "zero_relevant_count": self.zero_relevant_count,
            "precision_at_k": round(self.precision_at_k, 6),
            "recall_at_k": round(self.recall_at_k, 6),
            "mrr": round(self.mrr, 6),
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "zero_hit_rate": round(self.zero_hit_rate, 6),
            "intercept_rate": round(self.intercept_rate, 6),
            "downgrade_leak_rate": round(self.downgrade_leak_rate, 6),
            "gate_passed": self.gate_passed,
            "status": self.status,
            "gate_failures": list(self.gate_failures),
        }

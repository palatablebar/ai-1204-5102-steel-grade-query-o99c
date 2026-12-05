"""Public data contracts for beam search steel-grade query rewriting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from steel_grade_query.yield_floor_guard.contracts import DowngradeInterceptTicket


@dataclass(frozen=True)
class BeamConfig:
    """Hyperparameters governing length-normalized beam search decoding."""

    beam_width: int = 5
    max_steps: int = 4
    length_alpha: float = 0.65
    temperature: float = 1.0
    max_equivalents: int = 4

    def validate(self) -> None:
        if self.beam_width < 1:
            raise ValueError(f"beam_width must be >= 1, got {self.beam_width}")
        if self.max_steps < 1:
            raise ValueError(f"max_steps must be >= 1, got {self.max_steps}")
        if self.length_alpha < 0.0:
            raise ValueError(f"length_alpha must be >= 0.0, got {self.length_alpha}")
        if self.temperature <= 0.0:
            raise ValueError(f"temperature must be > 0.0, got {self.temperature}")


@dataclass(frozen=True)
class BeamHypothesis:
    """Single beam search state representing an expanded set of equivalent grades."""

    grades: tuple[str, ...]
    expression: str
    raw_log_score: float
    normalized_score: float
    step_count: int
    cycle_pruned_count: int = 0

    def canonical_state_key(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.grades)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "grades": list(self.grades),
            "expression": self.expression,
            "raw_log_score": round(self.raw_log_score, 6),
            "normalized_score": round(self.normalized_score, 6),
            "step_count": self.step_count,
            "cycle_pruned_count": self.cycle_pruned_count,
        }


@dataclass(frozen=True)
class RewriteResult:
    """End-to-end query rewrite output combining expanded expression and intercept tickets."""

    query_id: str
    raw_query: str
    edition_id: str
    edition_hash: str
    lock_version: int
    source_grades: tuple[str, ...]
    canonical_grade: str | None
    best_expression: str
    accepted_grades: tuple[str, ...]
    best_score: float
    beam_candidates: tuple[BeamHypothesis, ...]
    intercepted_tickets: tuple[DowngradeInterceptTicket, ...]
    warnings: tuple[str, ...] = field(default_factory=tuple)
    cycles_prevented: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "edition_id": self.edition_id,
            "edition_hash": self.edition_hash,
            "lock_version": self.lock_version,
            "source_grades": list(self.source_grades),
            "canonical_grade": self.canonical_grade,
            "best_expression": self.best_expression,
            "accepted_grades": list(self.accepted_grades),
            "best_score": round(self.best_score, 6),
            "beam_candidates": [hyp.to_dict() for hyp in self.beam_candidates],
            "intercepted_tickets": [t.to_dict() for t in self.intercepted_tickets],
            "warnings": list(self.warnings),
            "cycles_prevented": self.cycles_prevented,
        }

"""Public data contracts for yield-floor arbitration and downgrade intercept tickets."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class RulePriority(StrEnum):
    """Strict lexicographic rule priority tiers; hard gates cannot be overridden."""

    P0_YIELD_FLOOR = "P0_YIELD_FLOOR"
    P1_IMPACT_TOUGHNESS = "P1_IMPACT_TOUGHNESS"
    P2_ALLOY_AND_CHEMISTRY = "P2_ALLOY_AND_CHEMISTRY"
    P3_SOFT_PREFERENCE = "P3_SOFT_PREFERENCE"


class GuardVerdict(StrEnum):
    """Arbitration verdict for a candidate steel grade substitution."""

    ALLOW_EQUIVALENT = "allow_equivalent"
    ALLOW_UPGRADE = "allow_upgrade"
    INTERCEPT_DOWNGRADE = "intercept_downgrade"
    INTERCEPT_SAFETY = "intercept_safety"


@dataclass(frozen=True)
class SubstitutionCheckRequest:
    """Input describing a requested grade and candidate substitute under query constraints."""

    source_grade: str
    candidate_grade: str
    thickness_mm: float | None = None
    required_impact_temp_c: float | None = None
    required_impact_joules: float | None = None
    max_carbon_pct: float | None = None
    max_sulfur_pct: float | None = None
    max_ceq_pct: float | None = None
    soft_similarity: float = 0.0
    edition_id: str | None = None


@dataclass(frozen=True)
class DowngradeInterceptTicket:
    """Structured low-yield or safety downgrade intercept ticket (低屈服禁代拦截单)."""

    ticket_id: str
    edition_id: str
    source_grade: str
    candidate_grade: str
    rule_priority: RulePriority
    rule_code: str
    reason: str
    source_yield_mpa: float
    candidate_yield_mpa: float
    yield_deficit_mpa: float
    thickness_mm: float | None
    soft_similarity_ignored: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "edition_id": self.edition_id,
            "source_grade": self.source_grade,
            "candidate_grade": self.candidate_grade,
            "rule_priority": self.rule_priority.value,
            "rule_code": self.rule_code,
            "reason": self.reason,
            "source_yield_mpa": round(self.source_yield_mpa, 2),
            "candidate_yield_mpa": round(self.candidate_yield_mpa, 2),
            "yield_deficit_mpa": round(self.yield_deficit_mpa, 2),
            "thickness_mm": self.thickness_mm,
            "soft_similarity_ignored": round(self.soft_similarity_ignored, 4),
        }


@dataclass(frozen=True)
class GuardDecision:
    """Complete arbitration decision for one candidate substitution."""

    verdict: GuardVerdict
    allowed: bool
    edition_id: str
    source_grade: str
    candidate_grade: str
    effective_source_yield_mpa: float
    effective_candidate_yield_mpa: float
    soft_preference_score: float
    ticket: DowngradeInterceptTicket | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict.value,
            "allowed": self.allowed,
            "edition_id": self.edition_id,
            "source_grade": self.source_grade,
            "candidate_grade": self.candidate_grade,
            "effective_source_yield_mpa": round(self.effective_source_yield_mpa, 2),
            "effective_candidate_yield_mpa": round(self.effective_candidate_yield_mpa, 2),
            "soft_preference_score": round(self.soft_preference_score, 4),
            "ticket": self.ticket.to_dict() if self.ticket is not None else None,
            "notes": list(self.notes),
        }

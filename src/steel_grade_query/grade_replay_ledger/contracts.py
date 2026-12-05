"""Public data contracts for rewrite audit ledger persistence and cross-edition replay."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ReplayAuditEntry:
    """Persisted audit record capturing edition ID, rewrite expression, and blocked downgrades."""

    record_id: str
    query_id: str
    raw_query: str
    edition_id: str
    edition_hash: str
    lock_version: int
    rewrite_expression: str
    accepted_grades: tuple[str, ...]
    intercepted_tickets: tuple[dict[str, Any], ...]
    beam_score: float
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "edition_id": self.edition_id,
            "edition_hash": self.edition_hash,
            "lock_version": self.lock_version,
            "rewrite_expression": self.rewrite_expression,
            "accepted_grades": list(self.accepted_grades),
            "intercepted_tickets": list(self.intercepted_tickets),
            "beam_score": round(self.beam_score, 6),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class LedgerExportReceipt:
    """Receipt returned after atomically exporting the audit ledger snapshot to JSON."""

    output_path: str
    sha256_digest: str
    record_count: int
    edition_filter: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_path": self.output_path,
            "sha256_digest": self.sha256_digest,
            "record_count": self.record_count,
            "edition_filter": self.edition_filter,
        }


@dataclass(frozen=True)
class EditionReplayDiff:
    """Deterministic comparison of rewriting the same query across two standard editions."""

    raw_query: str
    baseline_edition_id: str
    candidate_edition_id: str
    baseline_expression: str
    candidate_expression: str
    baseline_accepted: tuple[str, ...]
    candidate_accepted: tuple[str, ...]
    added_grades: tuple[str, ...]
    removed_grades: tuple[str, ...]
    baseline_intercepted_grades: tuple[str, ...]
    candidate_intercepted_grades: tuple[str, ...]
    newly_intercepted_grades: tuple[str, ...]
    expression_changed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "baseline_edition_id": self.baseline_edition_id,
            "candidate_edition_id": self.candidate_edition_id,
            "baseline_expression": self.baseline_expression,
            "candidate_expression": self.candidate_expression,
            "baseline_accepted": list(self.baseline_accepted),
            "candidate_accepted": list(self.candidate_accepted),
            "added_grades": list(self.added_grades),
            "removed_grades": list(self.removed_grades),
            "baseline_intercepted_grades": list(self.baseline_intercepted_grades),
            "candidate_intercepted_grades": list(self.candidate_intercepted_grades),
            "newly_intercepted_grades": list(self.newly_intercepted_grades),
            "expression_changed": self.expression_changed,
        }

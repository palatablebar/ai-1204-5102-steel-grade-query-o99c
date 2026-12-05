"""Public data contracts for cross-standard equivalence classes and candidates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class EquivalenceCandidate:
    """Single steel grade candidate reachable within a cross-standard equivalence class."""

    code: str
    standard: str
    alloy_family: str
    canonical_representative: str
    hop_distance: int
    path_confidence: float
    edge_pmi: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "standard": self.standard,
            "alloy_family": self.alloy_family,
            "canonical_representative": self.canonical_representative,
            "hop_distance": self.hop_distance,
            "path_confidence": round(self.path_confidence, 4),
            "edge_pmi": round(self.edge_pmi, 4),
        }


@dataclass(frozen=True)
class CrosswalkCluster:
    """Deterministic equivalence class with an order-independent canonical representative."""

    cluster_id: str
    canonical_representative: str
    members: tuple[str, ...]
    standards_covered: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cluster_id": self.cluster_id,
            "canonical_representative": self.canonical_representative,
            "members": list(self.members),
            "standards_covered": list(self.standards_covered),
        }


@dataclass(frozen=True)
class CrosswalkIndex:
    """Version-scoped cross-standard equivalence index derived from an EditionSnapshot."""

    edition_id: str
    edition_hash: str
    clusters: tuple[CrosswalkCluster, ...]
    member_to_canonical: Mapping[str, str]
    member_to_cluster: Mapping[str, CrosswalkCluster]

    def canonical_of(self, grade_code: str) -> str | None:
        return self.member_to_canonical.get(grade_code)

    def cluster_of(self, grade_code: str) -> CrosswalkCluster | None:
        return self.member_to_cluster.get(grade_code)

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "edition_hash": self.edition_hash,
            "cluster_count": len(self.clusters),
            "clusters": [cluster.to_dict() for cluster in self.clusters],
        }

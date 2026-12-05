"""Immutable metallurgical dictionary snapshot contracts and cache telemetry."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping


@dataclass(frozen=True)
class ThicknessYieldPoint:
    """Single thickness bracket defining minimum yield strength (MPa) up to max_mm."""

    max_mm: float
    yield_mpa: float

    def to_dict(self) -> dict[str, float]:
        return {"max_mm": self.max_mm, "yield_mpa": self.yield_mpa}


@dataclass(frozen=True)
class GradeSpec:
    """Immutable smelting specification for one steel grade within a standard edition."""

    code: str
    standard: str
    alloy_family: str
    yield_mpa: float
    tensile_min_mpa: float
    impact_temp_c: float
    impact_joules: float
    max_c: float
    max_s: float
    max_p: float
    max_ceq: float
    thickness_derating: tuple[ThicknessYieldPoint, ...]
    mill_availability: float = 0.9

    def yield_at_thickness(self, thickness_mm: float | None) -> float:
        """Compute minimum yield strength (MPa) after applying thickness derating."""
        if thickness_mm is None or not self.thickness_derating:
            return self.yield_mpa
        ordered = sorted(self.thickness_derating, key=lambda pt: pt.max_mm)
        for point in ordered:
            if thickness_mm <= point.max_mm:
                return point.yield_mpa
        return ordered[-1].yield_mpa

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "standard": self.standard,
            "alloy_family": self.alloy_family,
            "yield_mpa": self.yield_mpa,
            "tensile_min_mpa": self.tensile_min_mpa,
            "impact_temp_c": self.impact_temp_c,
            "impact_joules": self.impact_joules,
            "max_c": self.max_c,
            "max_s": self.max_s,
            "max_p": self.max_p,
            "max_ceq": self.max_ceq,
            "thickness_derating": [pt.to_dict() for pt in self.thickness_derating],
            "mill_availability": self.mill_availability,
        }


@dataclass(frozen=True)
class CrosswalkEdgeSpec:
    """Weighted cross-standard mapping edge between two steel grades."""

    src: str
    dst: str
    confidence: float
    pmi: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "src": self.src,
            "dst": self.dst,
            "confidence": self.confidence,
            "pmi": self.pmi,
        }


@dataclass(frozen=True)
class EditionSnapshot:
    """Immutable metallurgical dictionary snapshot bound to (edition_id, edition_hash)."""

    edition_id: str
    edition_hash: str
    lock_version: int
    published_date: str
    description: str
    standard_priority: Mapping[str, int]
    safety_rules: Mapping[str, Any]
    grades: Mapping[str, GradeSpec]
    edges: tuple[CrosswalkEdgeSpec, ...]

    def cache_key(self) -> tuple[str, str]:
        return (self.edition_id, self.edition_hash)

    def get_grade(self, code: str) -> GradeSpec | None:
        return self.grades.get(code)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "edition_hash": self.edition_hash,
            "lock_version": self.lock_version,
            "published_date": self.published_date,
            "description": self.description,
            "grade_count": len(self.grades),
            "edge_count": len(self.edges),
            "grade_codes": sorted(self.grades.keys()),
        }


@dataclass(frozen=True)
class CacheTelemetry:
    """Observability counters proving version-hash-driven cache invalidation."""

    hits: int
    misses: int
    evictions: int
    cached_keys: tuple[str, ...]
    active_cache_key: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "evictions": self.evictions,
            "cached_keys": list(self.cached_keys),
            "active_cache_key": self.active_cache_key,
        }


def freeze_mapping(raw: dict[str, Any]) -> Mapping[str, Any]:
    """Wrap dictionary in read-only MappingProxyType to prevent caller mutation."""
    return MappingProxyType(dict(raw))

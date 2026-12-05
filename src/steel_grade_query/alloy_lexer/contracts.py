"""Public data contracts for steel grade lexical analysis with exact char offsets."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class TokenKind(StrEnum):
    """Typed token categories extracted from metallurgical procurement queries."""

    GRADE_CODE = "grade_code"
    STANDARD_PREFIX = "standard_prefix"
    THICKNESS_SPEC = "thickness_spec"
    DIMENSION_SPEC = "dimension_spec"
    CHEMISTRY_LIMIT = "chemistry_limit"
    IMPACT_TEMP = "impact_temp"
    IMPACT_ENERGY = "impact_energy"
    STEEL_FORM = "steel_form"
    NOISE_TOKEN = "noise_token"


@dataclass(frozen=True)
class AlloyToken:
    """Single lexical token anchored to exact character offsets in the raw query."""

    kind: TokenKind
    raw_text: str
    normalized: str
    start: int
    end: int
    confidence: float = 1.0
    metadata: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    def metadata_dict(self) -> dict[str, str]:
        return dict(self.metadata)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "raw_text": self.raw_text,
            "normalized": self.normalized,
            "start": self.start,
            "end": self.end,
            "confidence": round(self.confidence, 4),
            "metadata": self.metadata_dict(),
        }


@dataclass(frozen=True)
class ParsedThickness:
    """Structured plate/coil thickness specification parsed from query text."""

    nominal_mm: float
    tolerance_mm: float | None
    upper_mm: float | None
    start: int
    end: int
    raw_text: str

    def effective_thickness_mm(self) -> float:
        """Return governing maximum thickness for yield-strength derating checks."""
        if self.upper_mm is not None:
            return max(self.nominal_mm, self.upper_mm)
        if self.tolerance_mm is not None:
            return self.nominal_mm + abs(self.tolerance_mm)
        return self.nominal_mm

    def to_dict(self) -> dict[str, Any]:
        return {
            "nominal_mm": self.nominal_mm,
            "tolerance_mm": self.tolerance_mm,
            "upper_mm": self.upper_mm,
            "effective_mm": round(self.effective_thickness_mm(), 3),
            "start": self.start,
            "end": self.end,
            "raw_text": self.raw_text,
        }


@dataclass(frozen=True)
class ParsedChemistry:
    """Structured chemical element ceiling/floor constraint (e.g., C<=0.20%, S<=0.025%)."""

    element: str
    operator: str
    limit_pct: float
    start: int
    end: int
    raw_text: str
    is_valid: bool = True
    warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "element": self.element,
            "operator": self.operator,
            "limit_pct": self.limit_pct,
            "start": self.start,
            "end": self.end,
            "raw_text": self.raw_text,
            "is_valid": self.is_valid,
            "warning": self.warning,
        }


@dataclass(frozen=True)
class ParsedImpact:
    """Structured Charpy V-notch impact test temperature and minimum energy requirement."""

    temp_c: float | None
    min_joules: float | None
    start: int
    end: int
    raw_text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "temp_c": self.temp_c,
            "min_joules": self.min_joules,
            "start": self.start,
            "end": self.end,
            "raw_text": self.raw_text,
        }


@dataclass(frozen=True)
class LexerResult:
    """Complete lexical analysis output with guaranteed raw-string offset alignment."""

    raw_query: str
    tokens: tuple[AlloyToken, ...]
    grade_mentions: tuple[str, ...]
    thickness_specs: tuple[ParsedThickness, ...]
    chemistry_limits: tuple[ParsedChemistry, ...]
    impact_specs: tuple[ParsedImpact, ...]
    warnings: tuple[str, ...]
    char_count: int
    has_fullwidth: bool
    has_zero_width: bool

    def governing_thickness_mm(self) -> float | None:
        if not self.thickness_specs:
            return None
        return max(spec.effective_thickness_mm() for spec in self.thickness_specs)

    def governing_impact_temp_c(self) -> float | None:
        temps = [spec.temp_c for spec in self.impact_specs if spec.temp_c is not None]
        return min(temps) if temps else None

    def governing_impact_joules(self) -> float | None:
        energies = [spec.min_joules for spec in self.impact_specs if spec.min_joules is not None]
        return max(energies) if energies else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "char_count": self.char_count,
            "has_fullwidth": self.has_fullwidth,
            "has_zero_width": self.has_zero_width,
            "grade_mentions": list(self.grade_mentions),
            "governing_thickness_mm": self.governing_thickness_mm(),
            "governing_impact_temp_c": self.governing_impact_temp_c(),
            "governing_impact_joules": self.governing_impact_joules(),
            "thickness_specs": [item.to_dict() for item in self.thickness_specs],
            "chemistry_limits": [item.to_dict() for item in self.chemistry_limits],
            "impact_specs": [item.to_dict() for item in self.impact_specs],
            "tokens": [tok.to_dict() for tok in self.tokens],
            "warnings": list(self.warnings),
        }

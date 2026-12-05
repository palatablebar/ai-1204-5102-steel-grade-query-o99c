"""Character-offset-preserving lexer for mixed CJK, full-width, and alloy specs."""

from __future__ import annotations

import re
from dataclasses import dataclass

from steel_grade_query.alloy_lexer.contracts import (
    AlloyToken,
    LexerResult,
    ParsedChemistry,
    ParsedImpact,
    ParsedThickness,
    TokenKind,
)

ZERO_WIDTH_CHARS = frozenset({"\u200b", "\u200c", "\u200d", "\ufeff", "\u2060"})

SYMBOL_FOLD_TABLE: dict[str, str] = {
    "\u3000": " ",
    "\u00a0": " ",
    "×": "*",
    "✕": "*",
    "≤": "<=",
    "≦": "<=",
    "≥": ">=",
    "≧": ">=",
    "±": "+-",
    "℃": "C",
    "°": "C",
    "－": "-",
    "—": "-",
    "–": "-",
    "＝": "=",
    "．": ".",
    "％": "%",
    "／": "/",
}

# Known steel grade code patterns (ordered from most specific to general).
GRADE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9.])("
    r"(?:ASTM\s+)?A572\s*Gr\.?\s*50|"
    r"(?:ASTM\s+)?SA\s*516\s*Gr\.?\s*70|"
    r"(?:ASTM\s+)?A36|"
    r"(?:AISI\s*)?304|"
    r"06Cr19Ni10|"
    r"022Cr17Ni12Mo2|"
    r"1\.4301|"
    r"1\.4404|"
    r"SUS\s*304|"
    r"SUS\s*316L|"
    r"(?:GB(?:/T)?\s*\d+\s+)?Q(?:235|345|355|390|420)[A-ER]|"
    r"(?:JIS\s+G\d+\s+)?SM490[ABC]|"
    r"(?:JIS\s+G\d+\s+)?SS400|"
    r"(?:EN\s*\d*\s+)?S(?:235|355)(?:JR|J0|J2)|"
    r"(?:EN\s*\d*\s+)?P(?:235|355)GH"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)

THICKNESS_EXPLICIT_PATTERN = re.compile(
    r"(?:[δtT]\s*=?\s*)"
    r"(\d+(?:\.\d+)?)"
    r"(?:\s*(?:\+-|\+/-)\s*(\d+(?:\.\d+)?)|\s*-\s*(\d+(?:\.\d+)?))?"
    r"\s*mm\b",
    re.IGNORECASE,
)

DIMENSION_PLATE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(?:mm)?\s*\*\s*(\d+(?:\.\d+)?)(?:\s*\*\s*(\d+(?:\.\d+)?))?\s*(?:mm)?",
    re.IGNORECASE,
)

THICKNESS_PLAIN_MM_PATTERN = re.compile(
    r"(?<![A-Za-z0-9.*-])(\d+(?:\.\d+)?)\s*mm(?:\s*(?:厚板|中厚板|卷板|钢板))?",
    re.IGNORECASE,
)

CHEMISTRY_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(Ceq|Cr|Ni|Mo|Mn|Si|Nb|Ti|Al|Cu|C|S|P|V|N)\s*(<=|>=|<|>|=)\s*(-?\d+(?:\.\d+)?)\s*%?",
    re.IGNORECASE,
)

IMPACT_TEMP_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(-?\d+(?:\.\d+)?)\s*C(?:\s*(?:冲击|KV2|AKV))?(?:\s*(?:>=|>|=)\s*(\d+(?:\.\d+)?)\s*J)?",
    re.IGNORECASE,
)

IMPACT_ENERGY_PATTERN = re.compile(
    r"(?:冲击|KV2|AKV)?\s*(>=|>|=)\s*(\d+(?:\.\d+)?)\s*J\b",
    re.IGNORECASE,
)

STEEL_FORM_PATTERN = re.compile(
    r"低合金中厚板|中厚板|厚板|桥梁用钢|不锈钢卷板|压力容器板|建筑钢结构|碳素结构钢|低合金|锅炉筒体|食品级|现货直发|屈服下限校核"
)

UNKNOWN_ALNUM_CODE_PATTERN = re.compile(r"(?<![A-Za-z0-9.])([A-Z]{2,5}\d{3,5}[A-Z0-9]*)(?![A-Za-z0-9])")


@dataclass(frozen=True)
class FoldedStream:
    """Folded ASCII-normalized stream with exact per-character raw index mapping."""

    folded_text: str
    raw_starts: tuple[int, ...]
    raw_ends: tuple[int, ...]
    has_fullwidth: bool
    has_zero_width: bool

    def to_raw_span(self, folded_start: int, folded_end: int) -> tuple[int, int]:
        """Map a [folded_start, folded_end) span back to exact raw codepoint offsets."""
        if folded_start >= folded_end or not self.raw_starts:
            return (0, 0)
        clamped_end = min(folded_end - 1, len(self.raw_ends) - 1)
        return (self.raw_starts[folded_start], self.raw_ends[clamped_end])


def build_folded_stream(raw_query: str) -> FoldedStream:
    """Fold full-width and metallurgical Unicode glyphs while keeping exact raw offsets."""
    folded_chars: list[str] = []
    raw_starts: list[int] = []
    raw_ends: list[int] = []
    has_fullwidth = False
    has_zero_width = False

    for idx, ch in enumerate(raw_query):
        if ch in ZERO_WIDTH_CHARS:
            has_zero_width = True
            continue
        codepoint = ord(ch)
        if 0xFF01 <= codepoint <= 0xFF5E:
            has_fullwidth = True
            mapped = chr(codepoint - 0xFEE0)
        elif ch in SYMBOL_FOLD_TABLE:
            if ch == "\u3000" or codepoint >= 0xFF00:
                has_fullwidth = True
            mapped = SYMBOL_FOLD_TABLE[ch]
        else:
            mapped = ch

        for out_ch in mapped:
            folded_chars.append(out_ch)
            raw_starts.append(idx)
            raw_ends.append(idx + 1)

    return FoldedStream(
        folded_text="".join(folded_chars),
        raw_starts=tuple(raw_starts),
        raw_ends=tuple(raw_ends),
        has_fullwidth=has_fullwidth,
        has_zero_width=has_zero_width,
    )


def normalize_grade_code(raw_folded: str) -> str:
    """Normalize grade mentions across spacing and standard prefix variations."""
    cleaned = re.sub(r"\s+", "", raw_folded).upper()
    cleaned = re.sub(r"^(?:ASTM|EN\d*|JISG\d+|GB(?:/T)?\d+)", "", cleaned)
    cleaned = cleaned.replace("GR.", "Gr").replace("GR", "Gr")
    if cleaned == "304" or cleaned == "AISI304":
        return "AISI304"
    if cleaned == "06CR19NI10":
        return "06Cr19Ni10"
    if cleaned == "022CR17NI12MO2":
        return "022Cr17Ni12Mo2"
    if cleaned == "A572Gr50":
        return "A572Gr50"
    if cleaned == "SA516Gr70":
        return "SA516Gr70"
    return cleaned


def canonicalize_element(symbol: str) -> str:
    """Canonicalize chemical element symbol capitalization."""
    low = symbol.lower()
    if low == "ceq":
        return "Ceq"
    return low[0].upper() + low[1:]


def _span_overlaps(occupied: list[tuple[int, int]], start: int, end: int) -> bool:
    for occ_start, occ_end in occupied:
        if start < occ_end and occ_start < end:
            return True
    return False


def tokenize_alloy_query(raw_query: str) -> LexerResult:
    """Scan mixed-script steel procurement query into typed tokens with exact raw offsets."""
    if not isinstance(raw_query, str):
        raise TypeError("raw_query must be a string")

    stream = build_folded_stream(raw_query)
    folded = stream.folded_text
    occupied: list[tuple[int, int]] = []
    tokens: list[AlloyToken] = []
    grade_mentions: list[str] = []
    thickness_specs: list[ParsedThickness] = []
    chemistry_limits: list[ParsedChemistry] = []
    impact_specs: list[ParsedImpact] = []
    warnings: list[str] = []

    if not folded.strip():
        warnings.append("empty_or_whitespace_query")
        return LexerResult(
            raw_query=raw_query,
            tokens=(),
            grade_mentions=(),
            thickness_specs=(),
            chemistry_limits=(),
            impact_specs=(),
            warnings=tuple(warnings),
            char_count=len(raw_query),
            has_fullwidth=stream.has_fullwidth,
            has_zero_width=stream.has_zero_width,
        )

    # Pass 1: Known steel grades (highest priority).
    for match in GRADE_PATTERN.finditer(folded):
        f_start, f_end = match.span()
        r_start, r_end = stream.to_raw_span(f_start, f_end)
        if _span_overlaps(occupied, r_start, r_end):
            continue
        raw_slice = raw_query[r_start:r_end]
        norm = normalize_grade_code(match.group(1))
        occupied.append((r_start, r_end))
        tokens.append(
            AlloyToken(
                kind=TokenKind.GRADE_CODE,
                raw_text=raw_slice,
                normalized=norm,
                start=r_start,
                end=r_end,
                confidence=0.98,
                metadata=(("canonical_mention", norm),),
            )
        )
        if norm not in grade_mentions:
            grade_mentions.append(norm)

    # Pass 2: Explicit thickness/tolerance specs (delta=16+-0.5mm, t=24mm, t16-25mm).
    for match in THICKNESS_EXPLICIT_PATTERN.finditer(folded):
        f_start, f_end = match.span()
        r_start, r_end = stream.to_raw_span(f_start, f_end)
        if _span_overlaps(occupied, r_start, r_end):
            continue
        nominal = float(match.group(1))
        tol = float(match.group(2)) if match.group(2) is not None else None
        upper = float(match.group(3)) if match.group(3) is not None else None
        raw_slice = raw_query[r_start:r_end]
        if nominal <= 0.0 or nominal > 500.0:
            warnings.append(f"implausible_thickness_mm:{nominal}")
        occupied.append((r_start, r_end))
        spec = ParsedThickness(
            nominal_mm=nominal,
            tolerance_mm=tol,
            upper_mm=upper,
            start=r_start,
            end=r_end,
            raw_text=raw_slice,
        )
        thickness_specs.append(spec)
        tokens.append(
            AlloyToken(
                kind=TokenKind.THICKNESS_SPEC,
                raw_text=raw_slice,
                normalized=f"t={spec.effective_thickness_mm():.2f}mm",
                start=r_start,
                end=r_end,
                confidence=0.96,
                metadata=(("effective_mm", f"{spec.effective_thickness_mm():.2f}"),),
            )
        )

    # Pass 3: Plate/coil dimensions (12mm*2000*6000 or 3.0x1500mm).
    for match in DIMENSION_PLATE_PATTERN.finditer(folded):
        f_start, f_end = match.span()
        r_start, r_end = stream.to_raw_span(f_start, f_end)
        if _span_overlaps(occupied, r_start, r_end):
            continue
        thick = float(match.group(1))
        width = float(match.group(2))
        length = float(match.group(3)) if match.group(3) is not None else None
        raw_slice = raw_query[r_start:r_end]
        occupied.append((r_start, r_end))
        spec = ParsedThickness(
            nominal_mm=thick,
            tolerance_mm=None,
            upper_mm=None,
            start=r_start,
            end=r_end,
            raw_text=raw_slice,
        )
        thickness_specs.append(spec)
        norm_dim = f"{thick:g}*{width:g}" + (f"*{length:g}" if length is not None else "")
        tokens.append(
            AlloyToken(
                kind=TokenKind.DIMENSION_SPEC,
                raw_text=raw_slice,
                normalized=norm_dim,
                start=r_start,
                end=r_end,
                confidence=0.94,
                metadata=(("thickness_mm", f"{thick:g}"), ("width_mm", f"{width:g}")),
            )
        )

    # Pass 4: Plain mm thickness (e.g. 50mm厚板, 16mm).
    for match in THICKNESS_PLAIN_MM_PATTERN.finditer(folded):
        f_start, f_end = match.span()
        r_start, r_end = stream.to_raw_span(f_start, f_end)
        if _span_overlaps(occupied, r_start, r_end):
            continue
        nominal = float(match.group(1))
        raw_slice = raw_query[r_start:r_end]
        if nominal <= 0.0 or nominal > 500.0:
            warnings.append(f"implausible_thickness_mm:{nominal}")
        occupied.append((r_start, r_end))
        spec = ParsedThickness(
            nominal_mm=nominal,
            tolerance_mm=None,
            upper_mm=None,
            start=r_start,
            end=r_end,
            raw_text=raw_slice,
        )
        thickness_specs.append(spec)
        tokens.append(
            AlloyToken(
                kind=TokenKind.THICKNESS_SPEC,
                raw_text=raw_slice,
                normalized=f"t={nominal:.2f}mm",
                start=r_start,
                end=r_end,
                confidence=0.90,
                metadata=(("effective_mm", f"{nominal:.2f}"),),
            )
        )

    # Pass 5: Chemistry ceilings/floors (C<=0.20%, S<=0.025%, Ceq<=0.43%).
    for match in CHEMISTRY_PATTERN.finditer(folded):
        f_start, f_end = match.span()
        r_start, r_end = stream.to_raw_span(f_start, f_end)
        if _span_overlaps(occupied, r_start, r_end):
            continue
        element = canonicalize_element(match.group(1))
        op = match.group(2)
        val = float(match.group(3))
        raw_slice = raw_query[r_start:r_end]
        is_valid = 0.0 <= val <= 100.0
        warn_msg = ""
        if not is_valid:
            warn_msg = f"invalid_chemistry_pct:{element}{op}{val}"
            warnings.append(warn_msg)
        occupied.append((r_start, r_end))
        chem = ParsedChemistry(
            element=element,
            operator=op,
            limit_pct=val,
            start=r_start,
            end=r_end,
            raw_text=raw_slice,
            is_valid=is_valid,
            warning=warn_msg,
        )
        chemistry_limits.append(chem)
        tokens.append(
            AlloyToken(
                kind=TokenKind.CHEMISTRY_LIMIT,
                raw_text=raw_slice,
                normalized=f"{element}{op}{val:.4f}%",
                start=r_start,
                end=r_end,
                confidence=0.95 if is_valid else 0.35,
                metadata=(("element", element), ("operator", op), ("valid", str(is_valid).lower())),
            )
        )

    # Pass 6: Charpy impact temperature + optional energy (-20C冲击>=34J, 0C冲击).
    for match in IMPACT_TEMP_PATTERN.finditer(folded):
        f_start, f_end = match.span()
        r_start, r_end = stream.to_raw_span(f_start, f_end)
        if _span_overlaps(occupied, r_start, r_end):
            continue
        temp_c = float(match.group(1))
        joules = float(match.group(2)) if match.group(2) is not None else None
        raw_slice = raw_query[r_start:r_end]
        occupied.append((r_start, r_end))
        imp = ParsedImpact(
            temp_c=temp_c,
            min_joules=joules,
            start=r_start,
            end=r_end,
            raw_text=raw_slice,
        )
        impact_specs.append(imp)
        norm_imp = f"KV2@{temp_c:g}C" + (f">={joules:g}J" if joules is not None else "")
        tokens.append(
            AlloyToken(
                kind=TokenKind.IMPACT_TEMP,
                raw_text=raw_slice,
                normalized=norm_imp,
                start=r_start,
                end=r_end,
                confidence=0.95,
                metadata=(("temp_c", f"{temp_c:g}"),),
            )
        )

    # Pass 7: Standalone Charpy impact energy (>=47J).
    for match in IMPACT_ENERGY_PATTERN.finditer(folded):
        f_start, f_end = match.span()
        r_start, r_end = stream.to_raw_span(f_start, f_end)
        if _span_overlaps(occupied, r_start, r_end):
            continue
        joules = float(match.group(2))
        raw_slice = raw_query[r_start:r_end]
        occupied.append((r_start, r_end))
        impact_specs.append(
            ParsedImpact(
                temp_c=None,
                min_joules=joules,
                start=r_start,
                end=r_end,
                raw_text=raw_slice,
            )
        )
        tokens.append(
            AlloyToken(
                kind=TokenKind.IMPACT_ENERGY,
                raw_text=raw_slice,
                normalized=f"KV2>={joules:g}J",
                start=r_start,
                end=r_end,
                confidence=0.92,
                metadata=(("min_joules", f"{joules:g}"),),
            )
        )

    # Pass 8: Domain product-form keywords.
    for match in STEEL_FORM_PATTERN.finditer(folded):
        f_start, f_end = match.span()
        r_start, r_end = stream.to_raw_span(f_start, f_end)
        if _span_overlaps(occupied, r_start, r_end):
            continue
        raw_slice = raw_query[r_start:r_end]
        occupied.append((r_start, r_end))
        tokens.append(
            AlloyToken(
                kind=TokenKind.STEEL_FORM,
                raw_text=raw_slice,
                normalized=raw_slice,
                start=r_start,
                end=r_end,
                confidence=0.88,
            )
        )

    # Pass 9: Unrecognized grade-like alphanumeric strings flagged as noise tokens.
    for match in UNKNOWN_ALNUM_CODE_PATTERN.finditer(folded):
        f_start, f_end = match.span()
        r_start, r_end = stream.to_raw_span(f_start, f_end)
        if _span_overlaps(occupied, r_start, r_end):
            continue
        raw_slice = raw_query[r_start:r_end]
        occupied.append((r_start, r_end))
        warnings.append(f"unrecognized_grade_like_code:{match.group(1)}")
        tokens.append(
            AlloyToken(
                kind=TokenKind.NOISE_TOKEN,
                raw_text=raw_slice,
                normalized=match.group(1),
                start=r_start,
                end=r_end,
                confidence=0.25,
            )
        )

    tokens.sort(key=lambda t: (t.start, t.end))
    return LexerResult(
        raw_query=raw_query,
        tokens=tuple(tokens),
        grade_mentions=tuple(grade_mentions),
        thickness_specs=tuple(thickness_specs),
        chemistry_limits=tuple(chemistry_limits),
        impact_specs=tuple(impact_specs),
        warnings=tuple(warnings),
        char_count=len(raw_query),
        has_fullwidth=stream.has_fullwidth,
        has_zero_width=stream.has_zero_width,
    )

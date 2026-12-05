"""Dictionary-driven steel grade lexicon with exact folded-stream matching.

The lexer used to carry a hand-maintained regex of "known" grade codes. That made
every upstream catalog addition (for example ``Q460C``) a silent zero-recall
miss until a developer edited the regex, and the next catalog release was missed
again. This module builds the recognizer purely from the active edition's grade
dictionary instead, so new codes become searchable as soon as the snapshot
changes and withdrawn codes disappear with the same mechanism.

Matching rules that keep the surrounding query intact:

* Grade surface forms are assembled from alphanumeric segments of each dictionary
  code, allowing optional whitespace (``SUS 304``, ``A572 Gr.50``) and optional
  standard prefixes (``ASTM``/``EN 10025``/``JIS G3106``/``GB/T 1591``).
* Alternatives are ordered longest-code-first so ``Q460C`` is never reduced to a
  shorter ``Q460`` prefix.
* A grade may not be followed by a letter, and a code ending in a digit may not
  be followed by another digit. This stops a grade pattern from being carved out
  of a longer grade/number run, while still allowing a thickness clause to follow
  a letter-ending code (``Q355B16mm``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# Split a grade code into alternating alphanumeric segments while keeping dotted
# numeric codes (``1.4301``) together.
_CODE_SEGMENT_RE = re.compile(r"[A-Za-z]+|\d+(?:\.\d+)?|\.\d+")

_STANDARD_PREFIX = (
    r"(?:(?:ASTM|AISI|DIN|JIS\s*G?\s*\d*|EN\s*\d*|GB(?:/T)?\s*\d*|ISO\s*\d*)\s*)?"
)

# A surface form must not start in the middle of a longer alphanumeric run, so
# ``ASTM A572 Gr.50`` still matches while ``Q355B`` inside ``XQ355B`` does not.
_LEFT_BOUNDARY = r"(?<![A-Za-z0-9])"
# Never match when a letter continues the token (prevents Q460 prefixing Q460C).
_RIGHT_BOUNDARY = r"(?![A-Za-z])"


def _segment_pattern(segment: str) -> str:
    if segment.lower() == "gr":
        # ASTM writes ``Gr.50`` / ``Gr 50``; tolerate the optional dot.
        return r"Gr\.?"
    return re.escape(segment)


def build_code_pattern_source(code: str) -> str:
    """Build the whitespace/prefix-tolerant regex source for one dictionary code."""
    segments = _CODE_SEGMENT_RE.findall(code)
    if not segments:
        segments = [code]
    body = r"\s*".join(_segment_pattern(seg) for seg in segments)
    return f"{_LEFT_BOUNDARY}{_STANDARD_PREFIX}{body}{_RIGHT_BOUNDARY}"


@dataclass(frozen=True)
class LexiconEntry:
    """One recognized dictionary grade and its compiled surface pattern."""

    code: str
    standard: str
    pattern_source: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class GradeLexicon:
    """Immutable grade recognizer derived from an edition snapshot or config catalog."""

    edition_id: str
    edition_hash: str
    source: str
    codes: tuple[str, ...]
    entries: tuple[LexiconEntry, ...]
    combined: re.Pattern[str]

    def cache_key(self) -> tuple[str, str]:
        return (self.edition_id, self.edition_hash)

    def code_for_group(self, group_name: str) -> str:
        index = int(group_name[1:])
        return self.entries[index].code

    def standard_for_code(self, code: str) -> str:
        for entry in self.entries:
            if entry.code == code:
                return entry.standard
        return "STD"

    def __contains__(self, code: object) -> bool:
        return isinstance(code, str) and code in self.codes

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "edition_id": self.edition_id,
            "edition_hash": self.edition_hash,
            "source": self.source,
            "grade_count": len(self.codes),
            "grade_codes": list(self.codes),
        }

    def find_matches(self, folded: str) -> list[tuple[int, int, str]]:
        """Return non-overlapping ``(folded_start, folded_end, code)`` matches.

        A match that would split a digit run is rejected; the scan resumes after it
        so a later valid alternative can still be found.
        """
        matches: list[tuple[int, int, str]] = []
        for match in self.combined.finditer(folded):
            group = match.lastgroup
            if group is None:
                continue
            code = self.code_for_group(group)
            start, end = match.span()
            if code[-1:].isdigit() and end < len(folded) and folded[end].isdigit():
                # Do not carve a numeric prefix out of a longer number.
                continue
            matches.append((start, end, code))
        return matches


def build_grade_lexicon(
    edition_id: str,
    edition_hash: str,
    grade_pairs: Iterable[tuple[str, str]],
    source: str = "snapshot",
) -> GradeLexicon:
    """Compile the recognizer from ``(code, standard)`` pairs.

    Alternatives are sorted by descending code length so longest codes win at the
    same start position; equal lengths fall back to lexicographic order for
    deterministic output regardless of dictionary iteration order.
    """
    deduped: dict[str, str] = {}
    for code, standard in grade_pairs:
        text = str(code)
        if not text:
            continue
        deduped.setdefault(text, str(standard or "STD"))

    ordered = sorted(deduped.items(), key=lambda item: (-len(item[0]), item[0]))
    entries: list[LexiconEntry] = []
    alternatives: list[str] = []
    for idx, (code, standard) in enumerate(ordered):
        pattern_source = build_code_pattern_source(code)
        entries.append(
            LexiconEntry(
                code=code,
                standard=standard,
                pattern_source=pattern_source,
                pattern=re.compile(pattern_source, re.IGNORECASE),
            )
        )
        alternatives.append(f"(?P<g{idx}>{pattern_source})")

    combined_source = "|".join(alternatives) if alternatives else r"(?!x)x"
    combined = re.compile(combined_source, re.IGNORECASE)
    return GradeLexicon(
        edition_id=str(edition_id),
        edition_hash=str(edition_hash),
        source=source,
        codes=tuple(code for code, _ in ordered),
        entries=tuple(entries),
        combined=combined,
    )


# Fallback catalog used only when the packaged config cannot be read. It mirrors
# the codes in ``configs/metallurgy_rules.json`` so a standalone lexer still works.
_FALLBACK_GRADE_PAIRS: tuple[tuple[str, str], ...] = (
    ("Q345B", "GB"),
    ("Q345D", "GB"),
    ("Q355B", "GB"),
    ("Q355D", "GB"),
    ("Q460C", "GB"),
    ("SM490A", "JIS"),
    ("SM490B", "JIS"),
    ("SM490C", "JIS"),
    ("S355JR", "EN"),
    ("S355J2", "EN"),
    ("S460ML", "EN"),
    ("Q235B", "GB"),
    ("SS400", "JIS"),
    ("A36", "ASTM"),
    ("A572Gr50", "ASTM"),
    ("S235JR", "EN"),
    ("Q345R", "GB"),
    ("P355GH", "EN"),
    ("SA516Gr70", "ASTM"),
    ("06Cr19Ni10", "GB"),
    ("SUS304", "JIS"),
    ("AISI304", "ASTM"),
    ("1.4301", "EN"),
    ("1.4404", "EN"),
)

_default_cache: dict[str, tuple[str, GradeLexicon]] = {}


def _default_config_candidates() -> list[Path]:
    candidates: list[Path] = []
    env_path = os.environ.get("STEEL_QUERY_CONFIG_PATH")
    if env_path:
        candidates.append(Path(env_path))
    repo_root = Path(__file__).resolve().parents[3]
    candidates.append(repo_root / "configs" / "metallurgy_rules.json")
    return candidates


def _catalog_pairs_from_config(raw_bytes: bytes) -> tuple[tuple[str, str], ...]:
    data = json.loads(raw_bytes.decode("utf-8"))
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for edition in data.get("editions", []):
        for grade in edition.get("grades", []):
            code = str(grade.get("code", ""))
            if code and code not in seen:
                seen.add(code)
                pairs.append((code, str(grade.get("standard", "STD"))))
    return tuple(pairs)


def default_lexicon() -> GradeLexicon:
    """Return a catalog-wide lexicon from the packaged config, re-keyed by its digest.

    The returned lexicon is cached by the config file's SHA-256, so an upstream
    word-list edit invalidates the previous recognizer the next time it is loaded.
    """
    for path in _default_config_candidates():
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            continue
        digest = hashlib.sha256(raw_bytes).hexdigest()
        cache_key = f"catalog:{digest}"
        cached = _default_cache.get(cache_key)
        if cached is not None:
            return cached[1]
        try:
            pairs = _catalog_pairs_from_config(raw_bytes)
        except (ValueError, TypeError, KeyError):
            pairs = ()
        if not pairs:
            pairs = _FALLBACK_GRADE_PAIRS
        lexicon = build_grade_lexicon(
            edition_id="__catalog__",
            edition_hash=digest,
            grade_pairs=pairs,
            source="config_catalog",
        )
        _default_cache.clear()
        _default_cache[cache_key] = (digest, lexicon)
        return lexicon

    lexicon = build_grade_lexicon(
        edition_id="__fallback__",
        edition_hash="fallback",
        grade_pairs=_FALLBACK_GRADE_PAIRS,
        source="embedded_fallback",
    )
    return lexicon

"""Public service facade coordinating lexing, crosswalk, safety guard, and beam rewrite."""

from __future__ import annotations

import hashlib
from typing import Sequence

from steel_grade_query.alloy_lexer.contracts import LexerResult
from steel_grade_query.alloy_lexer.lexicon import GradeLexicon, build_grade_lexicon
from steel_grade_query.alloy_lexer.service import AlloyLexerService
from steel_grade_query.beam_rewrite_engine.beam_decoder import (
    format_rewrite_expression,
    run_beam_decode,
    stable_logsumexp,
    stable_softmax,
)
from steel_grade_query.beam_rewrite_engine.contracts import (
    BeamConfig,
    BeamHypothesis,
    RewriteResult,
)
from steel_grade_query.smelt_dict_store.contracts import EditionSnapshot
from steel_grade_query.smelt_dict_store.service import SmeltDictStoreService
from steel_grade_query.standard_crosswalk.service import StandardCrosswalkService
from steel_grade_query.yield_floor_guard.contracts import DowngradeInterceptTicket
from steel_grade_query.yield_floor_guard.service import YieldFloorGuardService


class BeamRewriteEngineService:
    """End-to-end steel grade cross-standard query rewrite engine."""

    def __init__(
        self,
        lexer_service: AlloyLexerService,
        dict_service: SmeltDictStoreService,
        crosswalk_service: StandardCrosswalkService,
        guard_service: YieldFloorGuardService,
        default_config: BeamConfig | None = None,
    ) -> None:
        self._lexer = lexer_service
        self._dict_service = dict_service
        self._crosswalk = crosswalk_service
        self._guard = guard_service
        self._default_config = default_config or BeamConfig()
        self._lexicon_cache: dict[tuple[str, str], GradeLexicon] = {}

    def _lexicon_for_request(self, snapshot: EditionSnapshot) -> GradeLexicon:
        """Build or reuse a lexicon scoped to the snapshot's ``(edition_id, edition_hash)``.

        Caching by hash means an upstream word-list revision (or an edition switch)
        both invalidates the old vocabulary and makes withdrawn codes disappear.
        """
        key = snapshot.cache_key()
        cached = self._lexicon_cache.get(key)
        if cached is not None:
            return cached
        lexicon = build_grade_lexicon(
            edition_id=snapshot.edition_id,
            edition_hash=snapshot.edition_hash,
            grade_pairs=(
                (code, spec.standard) for code, spec in sorted(snapshot.grades.items())
            ),
            source="edition_snapshot",
        )
        self._lexicon_cache.clear()
        self._lexicon_cache[key] = lexicon
        return lexicon

    def lexicon_for_edition(self, edition_id: str | None = None) -> GradeLexicon:
        """Return the dictionary-driven grade lexicon for the active or named edition."""
        snapshot = (
            self._dict_service.get_edition_snapshot(edition_id)
            if edition_id is not None
            else self._dict_service.get_active_snapshot()
        )
        return self._lexicon_for_request(snapshot)

    def analyze_query(
        self,
        raw_query: str,
        edition_id: str | None = None,
    ) -> LexerResult:
        """Lex a query against the same dictionary that end-to-end rewriting uses."""
        lexicon = self.lexicon_for_edition(edition_id)
        return self._lexer.with_lexicon(lexicon).analyze(raw_query)

    def rewrite_query(
        self,
        raw_query: str,
        query_id: str | None = None,
        edition_id: str | None = None,
        config: BeamConfig | None = None,
    ) -> RewriteResult:
        """Lex, expand, safety-filter, and beam-decode a raw steel procurement query."""
        beam_cfg = config or self._default_config
        beam_cfg.validate()
        qid = query_id or _auto_query_id(raw_query)

        snapshot = (
            self._dict_service.get_edition_snapshot(edition_id)
            if edition_id is not None
            else self._dict_service.get_active_snapshot()
        )
        lexicon = self._lexicon_for_request(snapshot)
        lexer_result = self._lexer.with_lexicon(lexicon).analyze(raw_query)
        warnings = list(lexer_result.warnings)
        if not lexer_result.grade_mentions:
            warnings.append("no_known_steel_grade_found")
            return RewriteResult(
                query_id=qid,
                raw_query=raw_query,
                edition_id=snapshot.edition_id,
                edition_hash=snapshot.edition_hash,
                lock_version=snapshot.lock_version,
                source_grades=(),
                canonical_grade=None,
                best_expression="",
                accepted_grades=(),
                best_score=0.0,
                beam_candidates=(),
                intercepted_tickets=(),
                warnings=tuple(warnings),
                cycles_prevented=0,
            )

        primary_grade = lexer_result.grade_mentions[0]
        if snapshot.get_grade(primary_grade) is None:
            warnings.append(f"grade_absent_in_edition:{primary_grade}:{snapshot.edition_id}")
            return RewriteResult(
                query_id=qid,
                raw_query=raw_query,
                edition_id=snapshot.edition_id,
                edition_hash=snapshot.edition_hash,
                lock_version=snapshot.lock_version,
                source_grades=lexer_result.grade_mentions,
                canonical_grade=None,
                best_expression="",
                accepted_grades=(),
                best_score=0.0,
                beam_candidates=(),
                intercepted_tickets=(),
                warnings=tuple(warnings),
                cycles_prevented=0,
            )

        _, cw_index, raw_candidates = self._crosswalk.expand_equivalents(
            grade_code=primary_grade,
            edition_id=snapshot.edition_id,
        )
        canonical_grade = cw_index.canonical_of(primary_grade)

        # Include any additional grades explicitly mentioned in query (e.g. downgrade attempt
        # "Q355B 替换 Q235B" or cross-family "SUS304 混配 Q355B") so yield_floor_guard inspects them!
        candidate_pairs: dict[str, float] = {
            cand.code: cand.path_confidence for cand in raw_candidates
        }
        pmi_by_code: dict[str, float] = {
            cand.code: cand.edge_pmi for cand in raw_candidates
        }
        for extra_grade in lexer_result.grade_mentions[1:]:
            if extra_grade not in candidate_pairs:
                candidate_pairs[extra_grade] = 0.85
                pmi_by_code[extra_grade] = 1.8

        accepted_decisions, tickets = self._guard.filter_candidates(
            source_grade=primary_grade,
            candidate_pairs=list(candidate_pairs.items()),
            lexer_result=lexer_result,
            snapshot=snapshot,
        )

        if not accepted_decisions:
            warnings.append("all_candidates_intercepted_by_safety_guard")
            return RewriteResult(
                query_id=qid,
                raw_query=raw_query,
                edition_id=snapshot.edition_id,
                edition_hash=snapshot.edition_hash,
                lock_version=snapshot.lock_version,
                source_grades=lexer_result.grade_mentions,
                canonical_grade=canonical_grade,
                best_expression="",
                accepted_grades=(),
                best_score=0.0,
                beam_candidates=(),
                intercepted_tickets=tuple(tickets),
                warnings=tuple(warnings),
                cycles_prevented=0,
            )

        candidate_logits: dict[str, float] = {}
        standard_by_grade: dict[str, str] = {}
        for dec in accepted_decisions:
            spec = snapshot.get_grade(dec.candidate_grade)
            standard_by_grade[dec.candidate_grade] = spec.standard if spec else "STD"
            pmi_val = pmi_by_code.get(dec.candidate_grade, 1.5)
            candidate_logits[dec.candidate_grade] = 1.6 * dec.soft_preference_score + 0.45 * pmi_val

        constraint_clauses = _build_constraint_clauses(lexer_result, snapshot, primary_grade)
        # Ensure primary_grade itself passed safety gates before seeding beam from it.
        seed_grade = (
            primary_grade
            if primary_grade in candidate_logits
            else accepted_decisions[0].candidate_grade
        )
        beam_hyps, cycles_prevented = run_beam_decode(
            seed_grade=seed_grade,
            candidate_logits=candidate_logits,
            standard_by_grade=standard_by_grade,
            constraint_clauses=constraint_clauses,
            config=beam_cfg,
        )

        best_hyp: BeamHypothesis = beam_hyps[0]
        return RewriteResult(
            query_id=qid,
            raw_query=raw_query,
            edition_id=snapshot.edition_id,
            edition_hash=snapshot.edition_hash,
            lock_version=snapshot.lock_version,
            source_grades=lexer_result.grade_mentions,
            canonical_grade=canonical_grade,
            best_expression=best_hyp.expression,
            accepted_grades=best_hyp.grades,
            best_score=best_hyp.normalized_score,
            beam_candidates=beam_hyps,
            intercepted_tickets=tuple(tickets),
            warnings=tuple(warnings),
            cycles_prevented=cycles_prevented,
        )

    @staticmethod
    def score_logits(logits: Sequence[float], temperature: float = 1.0) -> tuple[float, tuple[float, ...]]:
        """Expose numerically stable logsumexp and softmax for verification and callers."""
        return stable_logsumexp(logits), stable_softmax(logits, temperature=temperature)

    @staticmethod
    def decode_custom_candidates(
        seed_grade: str,
        candidate_logits: dict[str, float],
        standard_by_grade: dict[str, str],
        constraint_clauses: Sequence[str] = (),
        config: BeamConfig | None = None,
    ) -> tuple[tuple[BeamHypothesis, ...], int]:
        """Run deterministic length-normalized beam search directly on candidate logits."""
        return run_beam_decode(
            seed_grade=seed_grade,
            candidate_logits=candidate_logits,
            standard_by_grade=standard_by_grade,
            constraint_clauses=constraint_clauses,
            config=config or BeamConfig(),
        )


def _auto_query_id(raw_query: str) -> str:
    digest = hashlib.sha256(raw_query.encode("utf-8")).hexdigest()[:10].upper()
    return f"Q-{digest}"


def _build_constraint_clauses(
    lexer_result: LexerResult,
    snapshot: EditionSnapshot,
    primary_grade: str,
) -> list[str]:
    clauses: list[str] = []
    thickness = lexer_result.governing_thickness_mm()
    spec = snapshot.get_grade(primary_grade)
    if thickness is not None:
        clauses.append(f"(t<={thickness:g}mm)")
        if spec is not None:
            floor_mpa = spec.yield_at_thickness(thickness)
            clauses.append(f"(ReH>={floor_mpa:g}MPa)")
    elif spec is not None:
        clauses.append(f"(ReH>={spec.yield_mpa:g}MPa)")

    req_temp = lexer_result.governing_impact_temp_c()
    req_j = lexer_result.governing_impact_joules()
    if req_temp is not None:
        clause = f"(KV2@{req_temp:g}C" + (f">={req_j:g}J)" if req_j is not None else ")")
        clauses.append(clause)
    elif req_j is not None:
        clauses.append(f"(KV2>={req_j:g}J)")

    for chem in lexer_result.chemistry_limits:
        if chem.is_valid:
            clauses.append(f"({chem.element}{chem.operator}{chem.limit_pct:g}%)")
    return clauses

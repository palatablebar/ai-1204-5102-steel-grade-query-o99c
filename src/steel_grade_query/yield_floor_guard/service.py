"""Public service facade for yield-floor safety arbitration and downgrade interception."""

from __future__ import annotations

from steel_grade_query.alloy_lexer.contracts import LexerResult
from steel_grade_query.smelt_dict_store.contracts import EditionSnapshot
from steel_grade_query.smelt_dict_store.service import SmeltDictStoreService
from steel_grade_query.yield_floor_guard.contracts import (
    DowngradeInterceptTicket,
    GuardDecision,
    SubstitutionCheckRequest,
)
from steel_grade_query.yield_floor_guard.floor_arbiter import evaluate_substitution


class YieldFloorGuardService:
    """Enforces metallurgical yield floor, Charpy impact, and alloy-family gates."""

    def __init__(self, dict_service: SmeltDictStoreService) -> None:
        self._dict_service = dict_service

    def check_substitution(
        self,
        request: SubstitutionCheckRequest,
        snapshot: EditionSnapshot | None = None,
    ) -> GuardDecision:
        """Evaluate a single candidate substitution against the active or explicit edition."""
        active_snap = snapshot
        if active_snap is None:
            active_snap = (
                self._dict_service.get_edition_snapshot(request.edition_id)
                if request.edition_id is not None
                else self._dict_service.get_active_snapshot()
            )
        return evaluate_substitution(request=request, snapshot=active_snap)

    def filter_candidates(
        self,
        source_grade: str,
        candidate_pairs: list[tuple[str, float]],
        lexer_result: LexerResult | None = None,
        snapshot: EditionSnapshot | None = None,
        edition_id: str | None = None,
    ) -> tuple[list[GuardDecision], list[DowngradeInterceptTicket]]:
        """Filter candidate substitutes under query constraints, separating accepted vs intercepted."""
        active_snap = snapshot
        if active_snap is None:
            active_snap = (
                self._dict_service.get_edition_snapshot(edition_id)
                if edition_id is not None
                else self._dict_service.get_active_snapshot()
            )

        thickness_mm = lexer_result.governing_thickness_mm() if lexer_result is not None else None
        req_temp = lexer_result.governing_impact_temp_c() if lexer_result is not None else None
        req_joules = lexer_result.governing_impact_joules() if lexer_result is not None else None
        max_c, max_s, max_ceq = _extract_chemistry_caps(lexer_result)

        accepted: list[GuardDecision] = []
        tickets: list[DowngradeInterceptTicket] = []
        for cand_code, soft_sim in candidate_pairs:
            req = SubstitutionCheckRequest(
                source_grade=source_grade,
                candidate_grade=cand_code,
                thickness_mm=thickness_mm,
                required_impact_temp_c=req_temp,
                required_impact_joules=req_joules,
                max_carbon_pct=max_c,
                max_sulfur_pct=max_s,
                max_ceq_pct=max_ceq,
                soft_similarity=soft_sim,
                edition_id=active_snap.edition_id,
            )
            decision = evaluate_substitution(request=req, snapshot=active_snap)
            if decision.allowed:
                accepted.append(decision)
            elif decision.ticket is not None:
                tickets.append(decision.ticket)

        accepted.sort(key=lambda d: (-round(d.soft_preference_score, 6), d.candidate_grade))
        tickets.sort(key=lambda t: (t.rule_priority.value, -round(t.yield_deficit_mpa, 4), t.candidate_grade))
        return accepted, tickets


def _extract_chemistry_caps(
    lexer_result: LexerResult | None,
) -> tuple[float | None, float | None, float | None]:
    if lexer_result is None:
        return (None, None, None)
    max_c: float | None = None
    max_s: float | None = None
    max_ceq: float | None = None
    for item in lexer_result.chemistry_limits:
        if not item.is_valid or item.operator not in {"<=", "<", "="}:
            continue
        if item.element == "C":
            max_c = item.limit_pct if max_c is None else min(max_c, item.limit_pct)
        elif item.element == "S":
            max_s = item.limit_pct if max_s is None else min(max_s, item.limit_pct)
        elif item.element == "Ceq":
            max_ceq = item.limit_pct if max_ceq is None else min(max_ceq, item.limit_pct)
    return (max_c, max_s, max_ceq)

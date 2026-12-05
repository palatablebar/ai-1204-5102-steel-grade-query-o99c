"""Lexicographic metallurgical safety arbiter with strict hard-gate short-circuiting."""

from __future__ import annotations

import hashlib

from steel_grade_query.smelt_dict_store.contracts import EditionSnapshot, GradeSpec
from steel_grade_query.yield_floor_guard.contracts import (
    DowngradeInterceptTicket,
    GuardDecision,
    GuardVerdict,
    RulePriority,
    SubstitutionCheckRequest,
)


def _make_ticket_id(
    edition_id: str,
    source_grade: str,
    candidate_grade: str,
    rule_code: str,
) -> str:
    raw = f"{edition_id}|{source_grade}|{candidate_grade}|{rule_code}".encode("utf-8")
    return f"INT-{hashlib.sha256(raw).hexdigest()[:10].upper()}"


def evaluate_substitution(
    request: SubstitutionCheckRequest,
    snapshot: EditionSnapshot,
) -> GuardDecision:
    """Arbitrate whether candidate_grade may substitute for source_grade under snapshot.

    Hard safety gates are checked in strict lexicographic order:
      1. P2 Alloy family lock (carbon vs stainless vs pressure vessel cannot cross-substitute)
      2. P0 Yield strength floor after thickness derating (no lower-yield substitution)
      3. P1 Charpy V-notch impact temperature ceiling and minimum impact energy
      4. P2 Chemistry caps (C, S, Ceq) from query or source grade specification
      5. P3 Soft preference score (only computed after all hard gates pass)
    """
    src_spec = snapshot.get_grade(request.source_grade)
    cand_spec = snapshot.get_grade(request.candidate_grade)
    if src_spec is None or cand_spec is None:
        missing = request.source_grade if src_spec is None else request.candidate_grade
        ticket = DowngradeInterceptTicket(
            ticket_id=_make_ticket_id(
                snapshot.edition_id,
                request.source_grade,
                request.candidate_grade,
                "UNKNOWN_GRADE_SPEC",
            ),
            edition_id=snapshot.edition_id,
            source_grade=request.source_grade,
            candidate_grade=request.candidate_grade,
            rule_priority=RulePriority.P0_YIELD_FLOOR,
            rule_code="UNKNOWN_GRADE_SPEC",
            reason=f"Grade specification absent from edition {snapshot.edition_id}: {missing}",
            source_yield_mpa=src_spec.yield_mpa if src_spec else 0.0,
            candidate_yield_mpa=cand_spec.yield_mpa if cand_spec else 0.0,
            yield_deficit_mpa=0.0,
            thickness_mm=request.thickness_mm,
            soft_similarity_ignored=request.soft_similarity,
        )
        return GuardDecision(
            verdict=GuardVerdict.INTERCEPT_SAFETY,
            allowed=False,
            edition_id=snapshot.edition_id,
            source_grade=request.source_grade,
            candidate_grade=request.candidate_grade,
            effective_source_yield_mpa=ticket.source_yield_mpa,
            effective_candidate_yield_mpa=ticket.candidate_yield_mpa,
            soft_preference_score=0.0,
            ticket=ticket,
            notes=("missing_grade_spec",),
        )

    eff_src_yield = src_spec.yield_at_thickness(request.thickness_mm)
    eff_cand_yield = cand_spec.yield_at_thickness(request.thickness_mm)
    rules = snapshot.safety_rules

    # Gate 1 (Hard): Alloy family isolation (e.g., stainless cannot be substituted by carbon steel).
    require_same_family = bool(rules.get("require_same_alloy_family", True))
    if require_same_family and src_spec.alloy_family != cand_spec.alloy_family:
        deficit = max(0.0, eff_src_yield - eff_cand_yield)
        ticket = DowngradeInterceptTicket(
            ticket_id=_make_ticket_id(
                snapshot.edition_id,
                src_spec.code,
                cand_spec.code,
                "ALLOY_FAMILY_MISMATCH",
            ),
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            rule_priority=RulePriority.P2_ALLOY_AND_CHEMISTRY,
            rule_code="ALLOY_FAMILY_MISMATCH",
            reason=(
                f"Cross-family substitution blocked: {src_spec.code} ({src_spec.alloy_family}) "
                f"cannot be replaced by {cand_spec.code} ({cand_spec.alloy_family})"
            ),
            source_yield_mpa=eff_src_yield,
            candidate_yield_mpa=eff_cand_yield,
            yield_deficit_mpa=deficit,
            thickness_mm=request.thickness_mm,
            soft_similarity_ignored=request.soft_similarity,
        )
        return GuardDecision(
            verdict=GuardVerdict.INTERCEPT_SAFETY,
            allowed=False,
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            effective_source_yield_mpa=eff_src_yield,
            effective_candidate_yield_mpa=eff_cand_yield,
            soft_preference_score=0.0,
            ticket=ticket,
            notes=("hard_gate_alloy_family",),
        )

    # Gate 2 (Hard P0): Yield strength floor after thickness derating.
    # High soft_similarity is strictly ignored here; lower yield ALWAYS triggers interception.
    if eff_cand_yield + 1e-9 < eff_src_yield:
        deficit = eff_src_yield - eff_cand_yield
        ticket = DowngradeInterceptTicket(
            ticket_id=_make_ticket_id(
                snapshot.edition_id,
                src_spec.code,
                cand_spec.code,
                "YIELD_FLOOR_VIOLATION",
            ),
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            rule_priority=RulePriority.P0_YIELD_FLOOR,
            rule_code="YIELD_FLOOR_VIOLATION",
            reason=(
                f"Yield floor downgrade intercepted: {cand_spec.code} ({eff_cand_yield:.1f} MPa) "
                f"< {src_spec.code} ({eff_src_yield:.1f} MPa) at t={request.thickness_mm or 16.0:g}mm"
            ),
            source_yield_mpa=eff_src_yield,
            candidate_yield_mpa=eff_cand_yield,
            yield_deficit_mpa=deficit,
            thickness_mm=request.thickness_mm,
            soft_similarity_ignored=request.soft_similarity,
        )
        return GuardDecision(
            verdict=GuardVerdict.INTERCEPT_DOWNGRADE,
            allowed=False,
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            effective_source_yield_mpa=eff_src_yield,
            effective_candidate_yield_mpa=eff_cand_yield,
            soft_preference_score=0.0,
            ticket=ticket,
            notes=("hard_gate_p0_yield_floor",),
        )

    # Gate 2b (Hard P0): Excessive over-grade yield check (weldability / ductility guard).
    max_overgrade = float(rules.get("max_yield_overgrade_mpa", 120.0))
    if eff_cand_yield - eff_src_yield > max_overgrade + 1e-9:
        ticket = DowngradeInterceptTicket(
            ticket_id=_make_ticket_id(
                snapshot.edition_id,
                src_spec.code,
                cand_spec.code,
                "EXCESSIVE_OVERGRADE_YIELD",
            ),
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            rule_priority=RulePriority.P0_YIELD_FLOOR,
            rule_code="EXCESSIVE_OVERGRADE_YIELD",
            reason=(
                f"Over-grade jump exceeds {max_overgrade:.0f} MPa weldability ceiling: "
                f"{cand_spec.code} ({eff_cand_yield:.1f} MPa) vs {src_spec.code} ({eff_src_yield:.1f} MPa)"
            ),
            source_yield_mpa=eff_src_yield,
            candidate_yield_mpa=eff_cand_yield,
            yield_deficit_mpa=0.0,
            thickness_mm=request.thickness_mm,
            soft_similarity_ignored=request.soft_similarity,
        )
        return GuardDecision(
            verdict=GuardVerdict.INTERCEPT_SAFETY,
            allowed=False,
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            effective_source_yield_mpa=eff_src_yield,
            effective_candidate_yield_mpa=eff_cand_yield,
            soft_preference_score=0.0,
            ticket=ticket,
            notes=("hard_gate_p0_overgrade",),
        )

    # Gate 3 (Hard P1): Charpy impact temperature ceiling and minimum impact energy (Joules).
    req_temp = (
        min(src_spec.impact_temp_c, request.required_impact_temp_c)
        if request.required_impact_temp_c is not None
        else src_spec.impact_temp_c
    )
    req_joules = (
        max(src_spec.impact_joules, request.required_impact_joules)
        if request.required_impact_joules is not None
        else src_spec.impact_joules
    )
    if cand_spec.impact_temp_c > req_temp + 1e-9:
        ticket = DowngradeInterceptTicket(
            ticket_id=_make_ticket_id(
                snapshot.edition_id,
                src_spec.code,
                cand_spec.code,
                "IMPACT_TEMP_DOWNGRADE",
            ),
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            rule_priority=RulePriority.P1_IMPACT_TOUGHNESS,
            rule_code="IMPACT_TEMP_DOWNGRADE",
            reason=(
                f"Charpy impact temperature too warm: {cand_spec.code} rated at {cand_spec.impact_temp_c:g}C "
                f"cannot satisfy required {req_temp:g}C"
            ),
            source_yield_mpa=eff_src_yield,
            candidate_yield_mpa=eff_cand_yield,
            yield_deficit_mpa=0.0,
            thickness_mm=request.thickness_mm,
            soft_similarity_ignored=request.soft_similarity,
        )
        return GuardDecision(
            verdict=GuardVerdict.INTERCEPT_DOWNGRADE,
            allowed=False,
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            effective_source_yield_mpa=eff_src_yield,
            effective_candidate_yield_mpa=eff_cand_yield,
            soft_preference_score=0.0,
            ticket=ticket,
            notes=("hard_gate_p1_impact_temp",),
        )

    if cand_spec.impact_joules + 1e-9 < req_joules:
        ticket = DowngradeInterceptTicket(
            ticket_id=_make_ticket_id(
                snapshot.edition_id,
                src_spec.code,
                cand_spec.code,
                "IMPACT_ENERGY_FLOOR_VIOLATION",
            ),
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            rule_priority=RulePriority.P1_IMPACT_TOUGHNESS,
            rule_code="IMPACT_ENERGY_FLOOR_VIOLATION",
            reason=(
                f"Charpy impact energy insufficient: {cand_spec.code} ({cand_spec.impact_joules:g}J) "
                f"< required {req_joules:g}J"
            ),
            source_yield_mpa=eff_src_yield,
            candidate_yield_mpa=eff_cand_yield,
            yield_deficit_mpa=0.0,
            thickness_mm=request.thickness_mm,
            soft_similarity_ignored=request.soft_similarity,
        )
        return GuardDecision(
            verdict=GuardVerdict.INTERCEPT_DOWNGRADE,
            allowed=False,
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            effective_source_yield_mpa=eff_src_yield,
            effective_candidate_yield_mpa=eff_cand_yield,
            soft_preference_score=0.0,
            ticket=ticket,
            notes=("hard_gate_p1_impact_energy",),
        )

    # Gate 4 (Hard P2): Explicit chemical caps (C, S, Ceq) from buyer query or edition tolerance.
    chem_violation = _check_chemistry_caps(request, src_spec, cand_spec, rules)
    if chem_violation is not None:
        rule_code, reason = chem_violation
        ticket = DowngradeInterceptTicket(
            ticket_id=_make_ticket_id(
                snapshot.edition_id,
                src_spec.code,
                cand_spec.code,
                rule_code,
            ),
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            rule_priority=RulePriority.P2_ALLOY_AND_CHEMISTRY,
            rule_code=rule_code,
            reason=reason,
            source_yield_mpa=eff_src_yield,
            candidate_yield_mpa=eff_cand_yield,
            yield_deficit_mpa=0.0,
            thickness_mm=request.thickness_mm,
            soft_similarity_ignored=request.soft_similarity,
        )
        return GuardDecision(
            verdict=GuardVerdict.INTERCEPT_SAFETY,
            allowed=False,
            edition_id=snapshot.edition_id,
            source_grade=src_spec.code,
            candidate_grade=cand_spec.code,
            effective_source_yield_mpa=eff_src_yield,
            effective_candidate_yield_mpa=eff_cand_yield,
            soft_preference_score=0.0,
            ticket=ticket,
            notes=("hard_gate_p2_chemistry",),
        )

    # Tier P3 (Soft): Rank accepted candidates only AFTER all hard safety gates succeed.
    verdict = (
        GuardVerdict.ALLOW_UPGRADE
        if eff_cand_yield > eff_src_yield + 1e-9
        else GuardVerdict.ALLOW_EQUIVALENT
    )
    soft_score = _compute_soft_preference(src_spec, cand_spec, request.soft_similarity)
    notes = ("all_hard_gates_passed", "upgrade_permitted" if verdict == GuardVerdict.ALLOW_UPGRADE else "equivalent_match")
    return GuardDecision(
        verdict=verdict,
        allowed=True,
        edition_id=snapshot.edition_id,
        source_grade=src_spec.code,
        candidate_grade=cand_spec.code,
        effective_source_yield_mpa=eff_src_yield,
        effective_candidate_yield_mpa=eff_cand_yield,
        soft_preference_score=soft_score,
        ticket=None,
        notes=notes,
    )


def _check_chemistry_caps(
    request: SubstitutionCheckRequest,
    src_spec: GradeSpec,
    cand_spec: GradeSpec,
    rules: dict[str, object] | object,
) -> tuple[str, str] | None:
    s_margin = float(rules.get("max_sulfur_tolerance_margin", 0.005)) if hasattr(rules, "get") else 0.005
    ceq_margin = float(rules.get("max_ceq_tolerance_margin", 0.02)) if hasattr(rules, "get") else 0.02

    if request.max_carbon_pct is not None and request.max_carbon_pct >= 0.0:
        if cand_spec.max_c > request.max_carbon_pct + 0.04 + 1e-9:
            return (
                "CARBON_CEILING_EXCEEDED",
                f"Candidate {cand_spec.code} max C={cand_spec.max_c:.3f}% exceeds buyer cap {request.max_carbon_pct:.3f}%",
            )
    if request.max_sulfur_pct is not None and request.max_sulfur_pct >= 0.0:
        if cand_spec.max_s > request.max_sulfur_pct + s_margin + 1e-9:
            return (
                "SULFUR_CEILING_EXCEEDED",
                f"Candidate {cand_spec.code} max S={cand_spec.max_s:.3f}% exceeds buyer cap {request.max_sulfur_pct:.3f}%",
            )
    if request.max_ceq_pct is not None and request.max_ceq_pct >= 0.0:
        if cand_spec.max_ceq > request.max_ceq_pct + ceq_margin + 1e-9:
            return (
                "CEQ_WELDABILITY_EXCEEDED",
                f"Candidate {cand_spec.code} max Ceq={cand_spec.max_ceq:.3f}% exceeds buyer cap {request.max_ceq_pct:.3f}%",
            )
    if cand_spec.max_s > src_spec.max_s + s_margin + 1e-9:
        return (
            "SULFUR_GRADE_REGRESSION",
            f"Candidate {cand_spec.code} sulfur cap {cand_spec.max_s:.3f}% regresses vs {src_spec.code} ({src_spec.max_s:.3f}%)",
        )
    return None


def _compute_soft_preference(
    src_spec: GradeSpec,
    cand_spec: GradeSpec,
    soft_similarity: float,
) -> float:
    clamped_sim = max(0.0, min(1.0, float(soft_similarity)))
    same_std_bonus = 0.08 if src_spec.standard == cand_spec.standard else 0.0
    exact_code_bonus = 0.12 if src_spec.code == cand_spec.code else 0.0
    return round(0.60 * clamped_sim + 0.20 * cand_spec.mill_availability + same_std_bonus + exact_code_bonus, 6)

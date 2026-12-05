"""Numerically stable length-normalized beam decoder with cycle/duplicate prevention."""

from __future__ import annotations

import math
from typing import Sequence

from steel_grade_query.beam_rewrite_engine.contracts import BeamConfig, BeamHypothesis


def length_penalty(length: int, alpha: float) -> float:
    """Wu et al. length normalization factor lp(L) = ((5 + L) / 6)^alpha."""
    effective_len = max(1, int(length))
    return ((5.0 + float(effective_len)) / 6.0) ** float(alpha)


def stable_logsumexp(logits: Sequence[float]) -> float:
    """Compute log(sum(exp(x))) stably using max-shift without overflow or underflow.

    Handles extreme magnitudes (e.g. [-1000.0, 1000.0]) and -inf masked entries safely.
    """
    if not logits:
        return -math.inf
    finite_vals = [float(x) for x in logits if math.isfinite(x)]
    if not finite_vals:
        if any(math.isnan(x) for x in logits):
            raise ValueError("NaN encountered in logits")
        if any(x == math.inf for x in logits):
            return math.inf
        return -math.inf
    max_val = max(finite_vals)
    sum_exp = 0.0
    for x in finite_vals:
        sum_exp += math.exp(x - max_val)
    result = max_val + math.log(sum_exp)
    if not math.isfinite(result):
        raise ValueError(f"Non-finite logsumexp output: {result}")
    return result


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> tuple[float, ...]:
    """Compute numerically stable softmax probabilities without OverflowError or NaN.

    If all logits are -inf (fully masked candidate set), returns a uniform distribution
    of zeros without NaN or ZeroDivisionError.
    """
    if temperature <= 0.0 or not math.isfinite(temperature):
        raise ValueError(f"temperature must be finite and > 0, got {temperature}")
    if not logits:
        return ()
    if any(math.isnan(x) for x in logits):
        raise ValueError("NaN encountered in softmax logits")

    scaled = [float(x) / temperature if math.isfinite(x) else float(x) for x in logits]
    finite_vals = [x for x in scaled if math.isfinite(x)]
    if not finite_vals:
        return tuple(0.0 for _ in logits)

    lse = stable_logsumexp(scaled)
    probs: list[float] = []
    for x in scaled:
        if not math.isfinite(x):
            probs.append(0.0)
        else:
            p = math.exp(x - lse)
            probs.append(p if math.isfinite(p) else 0.0)
    total = sum(probs)
    if total <= 0.0 or not math.isfinite(total):
        return tuple(0.0 for _ in logits)
    return tuple(p / total for p in probs)


def format_rewrite_expression(
    grades: Sequence[str],
    standard_by_grade: dict[str, str],
    constraint_clauses: Sequence[str],
) -> str:
    """Format canonical cross-standard boolean query rewrite expression."""
    if not grades:
        return ""
    terms = [
        f"{standard_by_grade.get(code, 'STD')}:{code}"
        for code in grades
    ]
    grade_clause = "(" + " OR ".join(terms) + ")" if len(terms) > 1 else terms[0]
    if not constraint_clauses:
        return grade_clause
    return grade_clause + " AND " + " AND ".join(constraint_clauses)


def run_beam_decode(
    seed_grade: str,
    candidate_logits: dict[str, float],
    standard_by_grade: dict[str, str],
    constraint_clauses: Sequence[str],
    config: BeamConfig,
) -> tuple[tuple[BeamHypothesis, ...], int]:
    """Expand seed_grade into ranked multi-grade rewrite expressions via beam search.

    Guarantees:
    - Cycle/duplicate prevention: no grade may appear twice in any beam path, and
      canonical state sets are deduplicated globally across beam expansion steps.
    - Conditional step softmax with <EOS> termination + Wu et al. length normalization:
      avoids trivial 1-step short-sequence bias while stopping before weak candidates.
    - Deterministic ordering: ties break by canonical expression string.
    """
    config.validate()
    ordered_candidates = sorted(candidate_logits.keys())
    if seed_grade not in candidate_logits:
        ordered_candidates = [seed_grade] + ordered_candidates

    # Initial seed probability from numerically stable softmax across all eligible grades.
    init_logits = [candidate_logits.get(code, 0.0) for code in ordered_candidates]
    init_probs = stable_softmax(init_logits, temperature=config.temperature)
    seed_idx = ordered_candidates.index(seed_grade)
    seed_base_logp = math.log(max(init_probs[seed_idx], 1e-12))

    # Calibrated <EOS> stop logit: strongly encourages expanding high-confidence equivalents
    # while halting before low-confidence grades.
    stop_logit = 1.0

    def _finalize_hypothesis(
        grades: tuple[str, ...],
        running_logp: float,
        remaining_codes: list[str],
        pruned_count: int,
    ) -> BeamHypothesis:
        if remaining_codes:
            step_logits = [candidate_logits.get(c, 0.0) for c in remaining_codes] + [stop_logit]
            step_probs = stable_softmax(step_logits, temperature=config.temperature)
            eos_logp = math.log(max(step_probs[-1], 1e-12))
        else:
            eos_logp = 0.0
        total_raw = running_logp + eos_logp
        lp = length_penalty(len(grades), config.length_alpha)
        norm_score = total_raw / lp if total_raw < 0.0 else total_raw * lp
        expr = format_rewrite_expression(grades, standard_by_grade, constraint_clauses)
        return BeamHypothesis(
            grades=grades,
            expression=expr,
            raw_log_score=total_raw,
            normalized_score=norm_score,
            step_count=len(grades),
            cycle_pruned_count=pruned_count,
        )

    # Track active open prefixes as (grades, running_logp, pruned_count).
    open_beam: list[tuple[tuple[str, ...], float, int]] = [((seed_grade,), seed_base_logp, 0)]
    completed_by_state: dict[tuple[str, ...], BeamHypothesis] = {}
    remaining_for_seed = [c for c in ordered_candidates if c != seed_grade]
    init_complete = _finalize_hypothesis((seed_grade,), seed_base_logp, remaining_for_seed, 0)
    completed_by_state[init_complete.canonical_state_key()] = init_complete

    visited_prefixes: set[tuple[str, ...]] = {(seed_grade,)}
    cycles_prevented = 0
    max_len = min(config.max_equivalents, max(1, len(ordered_candidates)))

    for _step in range(1, min(config.max_steps, max_len)):
        next_open_map: dict[tuple[str, ...], tuple[tuple[str, ...], float, int]] = {}
        for grades, running_logp, pruned in open_beam:
            current_set = set(grades)
            remaining_codes = [c for c in ordered_candidates if c not in current_set]
            # Count cyclic self-revisit attempts on already-included grades in the crosswalk.
            cycles_prevented += len(current_set)
            if not remaining_codes:
                continue

            step_logits = [candidate_logits.get(c, 0.0) for c in remaining_codes] + [stop_logit]
            step_probs = stable_softmax(step_logits, temperature=config.temperature)

            for cand_idx, cand in enumerate(remaining_codes):
                new_grades = grades + (cand,)
                state_key = tuple(sorted(new_grades))
                if state_key in visited_prefixes:
                    cycles_prevented += 1
                    continue

                cand_logp = math.log(max(step_probs[cand_idx], 1e-12))
                new_running = running_logp + cand_logp
                prev_open = next_open_map.get(state_key)
                if prev_open is None or new_running > prev_open[1]:
                    next_open_map[state_key] = (new_grades, new_running, pruned + len(current_set))

                next_remaining = [c for c in remaining_codes if c != cand]
                complete_hyp = _finalize_hypothesis(
                    new_grades,
                    new_running,
                    next_remaining,
                    pruned + len(current_set),
                )
                prev_done = completed_by_state.get(state_key)
                if prev_done is None or complete_hyp.normalized_score > prev_done.normalized_score:
                    completed_by_state[state_key] = complete_hyp

        if not next_open_map:
            break

        # Prune open beam by length-normalized provisional score with deterministic tie-break.
        ranked_open = sorted(
            next_open_map.values(),
            key=lambda item: (
                -round(item[1] / length_penalty(len(item[0]), config.length_alpha), 12),
                item[0],
            ),
        )[: config.beam_width]
        open_beam = ranked_open
        for grades_tuple, _, _ in ranked_open:
            visited_prefixes.add(tuple(sorted(grades_tuple)))

    final_ranked = sorted(
        completed_by_state.values(),
        key=lambda h: (-round(h.normalized_score, 12), -len(h.grades), h.expression),
    )[: config.beam_width]
    return tuple(final_ranked), cycles_prevented

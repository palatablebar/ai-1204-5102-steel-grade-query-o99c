"""Safe evaluation metrics and CAS rollout window controller."""

from __future__ import annotations

import hashlib
import math
from typing import Sequence

from steel_grade_query.rollout_window_mgr.contracts import (
    EvalQuerySample,
    RolloutEvalReport,
    RolloutGatePolicy,
)


def safe_div(numerator: float, denominator: float, default: float = 0.0) -> float:
    """Divide numerator by denominator without ZeroDivisionError, NaN, or Inf."""
    if denominator == 0.0 or not math.isfinite(denominator) or not math.isfinite(numerator):
        return default
    result = numerator / denominator
    return result if math.isfinite(result) else default


def _dcg_at_k(predicted: Sequence[str], relevant: set[str], k: int) -> float:
    dcg = 0.0
    for idx, grade in enumerate(predicted[:k], start=1):
        if grade in relevant:
            dcg += 1.0 / math.log2(idx + 1.0)
    return dcg


def _idcg_at_k(relevant_count: int, k: int) -> float:
    ideal_hits = min(relevant_count, k)
    if ideal_hits <= 0:
        return 0.0
    return sum(1.0 / math.log2(idx + 1.0) for idx in range(1, ideal_hits + 1))


def evaluate_rollout_batch(
    edition_id: str,
    samples: Sequence[EvalQuerySample],
    k: int = 4,
    policy: RolloutGatePolicy | None = None,
) -> RolloutEvalReport:
    """Compute finite ranking and safety metrics safely on normal, empty, or zero-hit batches."""
    gate_policy = policy or RolloutGatePolicy()
    top_k = max(1, int(k))
    total = len(samples)

    if total == 0:
        return RolloutEvalReport(
            edition_id=edition_id,
            total_queries=0,
            valid_eval_count=0,
            empty_query_count=0,
            zero_hit_count=0,
            zero_relevant_count=0,
            precision_at_k=0.0,
            recall_at_k=0.0,
            mrr=0.0,
            ndcg_at_k=0.0,
            zero_hit_rate=0.0,
            intercept_rate=0.0,
            downgrade_leak_rate=0.0,
            gate_passed=False,
            status="insufficient_samples",
            gate_failures=(f"total_queries=0 < min_eval_queries={gate_policy.min_eval_queries}",),
        )

    empty_query_count = 0
    zero_hit_count = 0
    zero_relevant_count = 0
    valid_eval_count = 0
    intercepted_queries = 0
    leaked_queries = 0

    precision_sum = 0.0
    recall_sum = 0.0
    mrr_sum = 0.0
    ndcg_sum = 0.0

    for sample in samples:
        if not sample.raw_query.strip():
            empty_query_count += 1
        if not sample.predicted_grades:
            zero_hit_count += 1
        if sample.intercepted_count > 0:
            intercepted_queries += 1
        if sample.downgrade_leaks > 0:
            leaked_queries += 1

        rel_set = {g for g in sample.relevant_grades if g}
        if not rel_set:
            zero_relevant_count += 1
            continue

        valid_eval_count += 1
        top_preds = list(sample.predicted_grades[:top_k])
        hits = sum(1 for g in top_preds if g in rel_set)
        precision_sum += safe_div(float(hits), float(len(top_preds)), default=0.0)
        recall_sum += safe_div(float(hits), float(len(rel_set)), default=0.0)

        rr = 0.0
        for rank_idx, grade in enumerate(top_preds, start=1):
            if grade in rel_set:
                rr = 1.0 / float(rank_idx)
                break
        mrr_sum += rr

        dcg = _dcg_at_k(top_preds, rel_set, top_k)
        idcg = _idcg_at_k(len(rel_set), top_k)
        ndcg_sum += safe_div(dcg, idcg, default=0.0)

    precision_at_k = safe_div(precision_sum, float(valid_eval_count), default=0.0)
    recall_at_k = safe_div(recall_sum, float(valid_eval_count), default=0.0)
    mrr = safe_div(mrr_sum, float(valid_eval_count), default=0.0)
    ndcg_at_k = safe_div(ndcg_sum, float(valid_eval_count), default=0.0)
    zero_hit_rate = safe_div(float(zero_hit_count), float(total), default=0.0)
    intercept_rate = safe_div(float(intercepted_queries), float(total), default=0.0)
    downgrade_leak_rate = safe_div(float(leaked_queries), float(total), default=0.0)

    failures: list[str] = []
    if valid_eval_count < gate_policy.min_eval_queries:
        failures.append(
            f"valid_eval_count={valid_eval_count} < min_eval_queries={gate_policy.min_eval_queries}"
        )
    if zero_hit_rate > gate_policy.max_zero_hit_rate + 1e-9:
        failures.append(
            f"zero_hit_rate={zero_hit_rate:.3f} > max_zero_hit_rate={gate_policy.max_zero_hit_rate:.3f}"
        )
    if mrr + 1e-9 < gate_policy.min_mrr:
        failures.append(f"mrr={mrr:.3f} < min_mrr={gate_policy.min_mrr:.3f}")
    if downgrade_leak_rate > gate_policy.max_downgrade_leak_rate + 1e-9:
        failures.append(
            f"downgrade_leak_rate={downgrade_leak_rate:.3f} > max={gate_policy.max_downgrade_leak_rate:.3f}"
        )

    gate_passed = len(failures) == 0
    status = (
        "ready_for_rollout"
        if gate_passed
        else ("insufficient_samples" if valid_eval_count < gate_policy.min_eval_queries else "gate_blocked")
    )
    return RolloutEvalReport(
        edition_id=edition_id,
        total_queries=total,
        valid_eval_count=valid_eval_count,
        empty_query_count=empty_query_count,
        zero_hit_count=zero_hit_count,
        zero_relevant_count=zero_relevant_count,
        precision_at_k=precision_at_k,
        recall_at_k=recall_at_k,
        mrr=mrr,
        ndcg_at_k=ndcg_at_k,
        zero_hit_rate=zero_hit_rate,
        intercept_rate=intercept_rate,
        downgrade_leak_rate=downgrade_leak_rate,
        gate_passed=gate_passed,
        status=status,
        gate_failures=tuple(failures),
    )


def assign_traffic_edition(
    query_key: str,
    active_edition_id: str,
    canary_edition_id: str | None,
    canary_ratio: float,
) -> str:
    """Deterministically route a query key to active or canary edition by hash bucket."""
    if not canary_edition_id or canary_ratio <= 0.0:
        return active_edition_id
    if canary_ratio >= 1.0:
        return canary_edition_id
    digest = hashlib.sha256(query_key.encode("utf-8")).digest()
    bucket = int.from_bytes(digest[:4], "big") / float(0xFFFFFFFF)
    return canary_edition_id if bucket < canary_ratio else active_edition_id

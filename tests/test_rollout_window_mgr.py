"""Unit tests for rollout_window_mgr (M6) covering TRAP-26 and TRAP-43."""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from steel_grade_query.core.edition_sqlite import (
    EditionSQLiteStore,
    OptimisticLockConflictError,
)
from steel_grade_query.rollout_window_mgr import (
    EvalQuerySample,
    RolloutGatePolicy,
    RolloutSwitchRequest,
    RolloutWindowMgrService,
)
from steel_grade_query.smelt_dict_store import SmeltDictStoreService


class TestRolloutWindowMgr(unittest.TestCase):
    """Verify CAS optimistic lock edition switching and zero-division-safe eval statistics."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_rollout_")
        self.db_path = Path(self._tmp.name) / "rollout.db"
        self.store = EditionSQLiteStore(self.db_path)
        self.store.seed_from_config(initial_edition_id="GB1591-2008")
        self.dict_store = SmeltDictStoreService(self.store)
        self.service = RolloutWindowMgrService(self.store, self.dict_store)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_trap26_cas_optimistic_lock_rejects_stale_version(self) -> None:
        """TRAP-26: Two concurrent switches from version 1 allow only the first; second raises conflict."""
        initial = self.service.get_rollout_state()
        self.assertEqual(initial.lock_version, 1)
        self.assertEqual(initial.active_edition_id, "GB1591-2008")

        # Operator A succeeds advancing version 1 -> 2.
        updated = self.service.switch_edition(
            RolloutSwitchRequest(
                target_edition_id="GB1591-2018",
                expected_version=1,
                operator="operator-a",
                reason="promote GB1591-2018",
            )
        )
        self.assertEqual(updated.lock_version, 2)
        self.assertEqual(updated.active_edition_id, "GB1591-2018")

        # Operator B attempts stale switch with expected_version=1 -> MUST fail and preserve GB1591-2018.
        with self.assertRaises(OptimisticLockConflictError) as ctx:
            self.service.switch_edition(
                RolloutSwitchRequest(
                    target_edition_id="GB1591-2024-TIGHT",
                    expected_version=1,
                    operator="operator-b",
                    reason="stale concurrent write",
                )
            )
        self.assertEqual(ctx.exception.expected_version, 1)
        self.assertEqual(ctx.exception.actual_version, 2)
        self.assertEqual(ctx.exception.current_edition_id, "GB1591-2018")

        # Verify committed state remained intact.
        after = self.service.get_rollout_state()
        self.assertEqual(after.active_edition_id, "GB1591-2018")
        self.assertEqual(after.lock_version, 2)

    def test_trap43_empty_query_batch_produces_finite_zero_metrics(self) -> None:
        """TRAP-43: Empty evaluation batch returns finite 0.0 metrics and insufficient_samples status."""
        report = self.service.evaluate_samples(edition_id="GB1591-2018", samples=[])
        self.assertEqual(report.total_queries, 0)
        self.assertEqual(report.valid_eval_count, 0)
        self.assertEqual(report.precision_at_k, 0.0)
        self.assertEqual(report.recall_at_k, 0.0)
        self.assertEqual(report.mrr, 0.0)
        self.assertEqual(report.ndcg_at_k, 0.0)
        self.assertEqual(report.zero_hit_rate, 0.0)
        self.assertFalse(report.gate_passed)
        self.assertEqual(report.status, "insufficient_samples")

        # Must serialize cleanly with allow_nan=False.
        serialized = json.dumps(report.to_dict(), allow_nan=False)
        self.assertIn("insufficient_samples", serialized)

    def test_trap43_zero_hit_and_zero_relevant_slices_never_divide_by_zero(self) -> None:
        """TRAP-43: Queries with empty predictions or empty ground-truth labels never raise or emit NaN."""
        samples = [
            EvalQuerySample("Z1", "", (), (), intercepted_count=0, downgrade_leaks=0),
            EvalQuerySample("Z2", "未知牌号 XYZ", (), ("Q355B",), intercepted_count=0, downgrade_leaks=0),
            EvalQuerySample("Z3", "Q355B", ("Q355B",), (), intercepted_count=1, downgrade_leaks=0),
        ]
        report = self.service.evaluate_samples(edition_id="GB1591-2018", samples=samples, k=4)
        self.assertEqual(report.empty_query_count, 1)
        self.assertEqual(report.zero_hit_count, 2)
        self.assertEqual(report.zero_relevant_count, 2)
        self.assertEqual(report.valid_eval_count, 1)
        for val in (
            report.precision_at_k,
            report.recall_at_k,
            report.mrr,
            report.ndcg_at_k,
            report.zero_hit_rate,
            report.intercept_rate,
        ):
            self.assertTrue(math.isfinite(val))

    def test_eval_gate_passes_on_healthy_batch_and_blocks_on_downgrade_leak(self) -> None:
        """Healthy batch passes rollout gate; any downgrade leak immediately blocks promotion."""
        healthy = [
            EvalQuerySample("H1", "Q355B", ("Q355B", "S355JR"), ("Q355B", "S355JR"), intercepted_count=2),
            EvalQuerySample("H2", "Q355D", ("Q355D", "S355J2"), ("Q355D", "S355J2"), intercepted_count=1),
            EvalQuerySample("H3", "SUS304", ("06Cr19Ni10", "SUS304"), ("06Cr19Ni10", "SUS304")),
        ]
        ok_report = self.service.evaluate_samples("GB1591-2018", healthy, policy=RolloutGatePolicy())
        self.assertTrue(ok_report.gate_passed)
        self.assertEqual(ok_report.status, "ready_for_rollout")
        self.assertAlmostEqual(ok_report.mrr, 1.0, places=6)

        leaked = list(healthy) + [
            EvalQuerySample("H4", "Q355B", ("Q235B",), ("Q355B",), downgrade_leaks=1),
        ]
        bad_report = self.service.evaluate_samples("GB1591-2018", leaked, policy=RolloutGatePolicy())
        self.assertFalse(bad_report.gate_passed)
        self.assertEqual(bad_report.status, "gate_blocked")
        self.assertTrue(any("downgrade_leak_rate" in f for f in bad_report.gate_failures))

    def test_canary_routing_deterministic_and_history_logged(self) -> None:
        """Canary traffic assignment is deterministic and edition history records every switch."""
        self.service.switch_edition(
            RolloutSwitchRequest(
                target_edition_id="GB1591-2018",
                expected_version=1,
                operator="release-bot",
                reason="canary test",
                canary_edition_id="GB1591-2024-TIGHT",
                canary_ratio=0.5,
            )
        )
        route_a = self.service.route_edition_for_query("order-key-alpha")
        route_b = self.service.route_edition_for_query("order-key-alpha")
        self.assertEqual(route_a, route_b)
        self.assertIn(route_a, {"GB1591-2018", "GB1591-2024-TIGHT"})

        history = self.service.list_history()
        self.assertGreaterEqual(len(history), 2)
        self.assertEqual(history[0]["to_edition_id"], "GB1591-2018")

    def test_switch_to_nonexistent_edition_rejected(self) -> None:
        """Switching to an unknown edition raises KeyError without bumping lock_version."""
        with self.assertRaises(KeyError):
            self.service.switch_edition(
                RolloutSwitchRequest(target_edition_id="NO-SUCH-EDITION", expected_version=1)
            )
        self.assertEqual(self.service.get_rollout_state().lock_version, 1)


if __name__ == "__main__":
    unittest.main()

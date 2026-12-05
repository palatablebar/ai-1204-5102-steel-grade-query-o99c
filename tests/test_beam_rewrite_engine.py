"""Unit tests for beam_rewrite_engine (M5) covering TRAP-31 and TRAP-49."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from steel_grade_query.alloy_lexer import AlloyLexerService
from steel_grade_query.beam_rewrite_engine import (
    BeamConfig,
    BeamRewriteEngineService,
    stable_logsumexp,
    stable_softmax,
)
from steel_grade_query.core.edition_sqlite import EditionSQLiteStore
from steel_grade_query.smelt_dict_store import SmeltDictStoreService
from steel_grade_query.standard_crosswalk import StandardCrosswalkService
from steel_grade_query.yield_floor_guard import YieldFloorGuardService


class TestBeamRewriteEngine(unittest.TestCase):
    """Verify length-normalized beam search, cycle prevention, and numerical stability."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_beam_")
        self.db_path = Path(self._tmp.name) / "beam.db"
        self.store = EditionSQLiteStore(self.db_path)
        self.store.seed_from_config(initial_edition_id="GB1591-2018")
        self.lexer = AlloyLexerService()
        self.dict_store = SmeltDictStoreService(self.store)
        self.crosswalk = StandardCrosswalkService(self.dict_store)
        self.guard = YieldFloorGuardService(self.dict_store)
        self.service = BeamRewriteEngineService(
            lexer_service=self.lexer,
            dict_service=self.dict_store,
            crosswalk_service=self.crosswalk,
            guard_service=self.guard,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_trap31_cycle_prevention_and_state_deduplication(self) -> None:
        """TRAP-31: Symmetric crosswalks must never produce duplicate grades or infinite cycles."""
        hyps, cycles_prevented = self.service.decode_custom_candidates(
            seed_grade="Q355B",
            candidate_logits={"Q355B": 3.0, "SM490B": 2.8, "S355JR": 2.7, "A572Gr50": 2.6},
            standard_by_grade={"Q355B": "GB", "SM490B": "JIS", "S355JR": "EN", "A572Gr50": "ASTM"},
            config=BeamConfig(beam_width=5, max_steps=6, length_alpha=0.65, max_equivalents=4),
        )
        self.assertGreater(cycles_prevented, 0)
        self.assertGreater(len(hyps), 0)

        seen_sets = set()
        for hyp in hyps:
            self.assertEqual(len(hyp.grades), len(set(hyp.grades)))
            state_key = hyp.canonical_state_key()
            self.assertNotIn(state_key, seen_sets)
            seen_sets.add(state_key)

    def test_trap31_length_normalization_avoids_trivial_single_term_bias(self) -> None:
        """TRAP-31: Positive length_alpha allows multi-grade cross-standard expansion to outrank 1-step."""
        hyps_norm, _ = self.service.decode_custom_candidates(
            seed_grade="Q355B",
            candidate_logits={"Q355B": 2.1, "SM490B": 2.0, "S355JR": 2.0, "A572Gr50": 1.9},
            standard_by_grade={"Q355B": "GB", "SM490B": "JIS", "S355JR": "EN", "A572Gr50": "ASTM"},
            config=BeamConfig(beam_width=5, max_steps=4, length_alpha=0.85, max_equivalents=4),
        )
        self.assertGreater(len(hyps_norm[0].grades), 1)
        self.assertIn("Q355B", hyps_norm[0].grades)

    def test_trap49_extreme_logits_logsumexp_and_softmax_never_overflow(self) -> None:
        """TRAP-49: Extreme logits [-1000, 1000] and very negative logits [-1200, -1199] stay finite."""
        lse_large = stable_logsumexp([1000.0, 1000.0, -1000.0])
        self.assertTrue(math.isfinite(lse_large))
        self.assertAlmostEqual(lse_large, 1000.0 + math.log(2.0), places=6)

        probs_large = stable_softmax([1000.0, 1000.0, -1000.0])
        self.assertAlmostEqual(sum(probs_large), 1.0, places=9)
        self.assertAlmostEqual(probs_large[0], 0.5, places=6)
        self.assertAlmostEqual(probs_large[1], 0.5, places=6)
        self.assertEqual(probs_large[2], 0.0)

        probs_tiny = stable_softmax([-1200.0, -1200.0, -1201.0])
        self.assertTrue(all(math.isfinite(p) for p in probs_tiny))
        self.assertAlmostEqual(sum(probs_tiny), 1.0, places=9)

    def test_trap49_all_neg_inf_masked_softmax_returns_safe_zeros(self) -> None:
        """TRAP-49: Fully masked (-inf) logit vectors produce clean zeros with no NaN or ZeroDivisionError."""
        lse_masked = stable_logsumexp([-math.inf, -math.inf])
        self.assertEqual(lse_masked, -math.inf)

        probs_masked = stable_softmax([-math.inf, -math.inf, -math.inf])
        self.assertEqual(probs_masked, (0.0, 0.0, 0.0))
        self.assertTrue(all(not math.isnan(p) for p in probs_masked))

        with self.assertRaises(ValueError):
            stable_softmax([1.0, float("nan")])

    def test_end_to_end_rewrite_blocks_downgrades_and_expands_equivalents(self) -> None:
        """Rewriting Q355B expands to S355JR/A572Gr50/SM490B while intercepting Q345B and Q235B."""
        res = self.service.rewrite_query("低合金中厚板 Q355B δ=16±0.5mm C≤0.20%", query_id="BEAM-1")
        self.assertEqual(res.edition_id, "GB1591-2018")
        self.assertEqual(res.canonical_grade, "Q355B")
        self.assertIn("GB:Q355B", res.best_expression)
        self.assertIn("Q355B", res.accepted_grades)
        self.assertNotIn("Q345B", res.accepted_grades)
        self.assertNotIn("Q235B", res.accepted_grades)

        intercepted = {t.candidate_grade for t in res.intercepted_tickets}
        self.assertIn("Q345B", intercepted)
        self.assertIn("Q235B", intercepted)

    def test_unknown_and_empty_queries_produce_clean_empty_rewrite(self) -> None:
        """Empty or unknown-grade queries return empty expression with explicit warnings."""
        res_empty = self.service.rewrite_query("", query_id="BEAM-EMPTY")
        self.assertEqual(res_empty.best_expression, "")
        self.assertEqual(res_empty.accepted_grades, ())
        self.assertIn("no_known_steel_grade_found", res_empty.warnings)

        res_deterministic = self.service.rewrite_query("桥梁用钢 Q355D t=24mm -20℃冲击≥34J", query_id="BEAM-DET")
        res_repeat = self.service.rewrite_query("桥梁用钢 Q355D t=24mm -20℃冲击≥34J", query_id="BEAM-DET")
        self.assertEqual(res_deterministic.best_expression, res_repeat.best_expression)
        self.assertEqual(res_deterministic.best_score, res_repeat.best_score)


if __name__ == "__main__":
    unittest.main()

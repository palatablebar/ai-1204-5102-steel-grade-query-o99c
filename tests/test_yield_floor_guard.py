"""Unit tests for yield_floor_guard (M4) covering TRAP-19 hard priority arbitration."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from steel_grade_query.alloy_lexer import AlloyLexerService
from steel_grade_query.core.edition_sqlite import EditionSQLiteStore
from steel_grade_query.smelt_dict_store import SmeltDictStoreService
from steel_grade_query.yield_floor_guard import (
    GuardVerdict,
    RulePriority,
    SubstitutionCheckRequest,
    YieldFloorGuardService,
)


class TestYieldFloorGuard(unittest.TestCase):
    """Verify strict lexicographic yield/impact/alloy gates and downgrade interception."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_guard_")
        self.db_path = Path(self._tmp.name) / "guard.db"
        self.store = EditionSQLiteStore(self.db_path)
        self.store.seed_from_config(initial_edition_id="GB1591-2018")
        self.dict_service = SmeltDictStoreService(self.store)
        self.guard = YieldFloorGuardService(self.dict_service)
        self.lexer = AlloyLexerService()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_trap19_high_soft_similarity_cannot_override_yield_floor(self) -> None:
        """TRAP-19: Even with soft_similarity=0.9999, substituting lower-yield grade is intercepted."""
        decision = self.guard.check_substitution(
            SubstitutionCheckRequest(
                source_grade="Q355B",
                candidate_grade="Q345B",
                thickness_mm=16.0,
                soft_similarity=0.9999,
                edition_id="GB1591-2018",
            )
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.verdict, GuardVerdict.INTERCEPT_DOWNGRADE)
        self.assertIsNotNone(decision.ticket)
        assert decision.ticket is not None
        self.assertEqual(decision.ticket.rule_priority, RulePriority.P0_YIELD_FLOOR)
        self.assertEqual(decision.ticket.rule_code, "YIELD_FLOOR_VIOLATION")
        self.assertEqual(decision.ticket.yield_deficit_mpa, 10.0)
        self.assertEqual(decision.ticket.soft_similarity_ignored, 0.9999)

    def test_trap19_thickness_derating_enforced_per_bracket(self) -> None:
        """TRAP-19: At t=50mm, Q355B derates to 335 MPa while Q345B derates to 325 MPa -> intercepted."""
        decision = self.guard.check_substitution(
            SubstitutionCheckRequest(
                source_grade="Q355B",
                candidate_grade="Q345B",
                thickness_mm=50.0,
                soft_similarity=0.95,
            )
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.effective_source_yield_mpa, 335.0)
        self.assertEqual(decision.effective_candidate_yield_mpa, 325.0)
        assert decision.ticket is not None
        self.assertEqual(decision.ticket.yield_deficit_mpa, 10.0)

    def test_impact_temperature_downgrade_intercepted(self) -> None:
        """Q355D (-20C) cannot be substituted by S355JR (+20C) despite equal 355 MPa yield."""
        decision = self.guard.check_substitution(
            SubstitutionCheckRequest(
                source_grade="Q355D",
                candidate_grade="S355JR",
                thickness_mm=16.0,
                soft_similarity=0.98,
            )
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.verdict, GuardVerdict.INTERCEPT_DOWNGRADE)
        assert decision.ticket is not None
        self.assertEqual(decision.ticket.rule_priority, RulePriority.P1_IMPACT_TOUGHNESS)
        self.assertEqual(decision.ticket.rule_code, "IMPACT_TEMP_DOWNGRADE")

    def test_cross_alloy_family_blocked(self) -> None:
        """Austenitic stainless SUS304 cannot be substituted by higher-yield carbon/HSLA Q355B."""
        decision = self.guard.check_substitution(
            SubstitutionCheckRequest(
                source_grade="SUS304",
                candidate_grade="Q355B",
                soft_similarity=0.99,
            )
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.verdict, GuardVerdict.INTERCEPT_SAFETY)
        assert decision.ticket is not None
        self.assertEqual(decision.ticket.rule_code, "ALLOY_FAMILY_MISMATCH")

    def test_valid_equivalent_and_upgrade_permitted(self) -> None:
        """Equal yield/impact (S355JR for Q355B) and safe upgrade (P355GH for Q345R) pass."""
        eq_dec = self.guard.check_substitution(
            SubstitutionCheckRequest(
                source_grade="Q355B",
                candidate_grade="S355JR",
                thickness_mm=16.0,
                soft_similarity=0.95,
            )
        )
        self.assertTrue(eq_dec.allowed)
        self.assertEqual(eq_dec.verdict, GuardVerdict.ALLOW_EQUIVALENT)
        self.assertIsNone(eq_dec.ticket)

        up_dec = self.guard.check_substitution(
            SubstitutionCheckRequest(
                source_grade="Q345R",
                candidate_grade="P355GH",
                thickness_mm=14.0,
                soft_similarity=0.94,
            )
        )
        self.assertTrue(up_dec.allowed)
        self.assertEqual(up_dec.verdict, GuardVerdict.ALLOW_UPGRADE)

    def test_filter_candidates_respects_query_chemistry_and_impact_limits(self) -> None:
        """Filter candidates honors buyer sulfur cap and -20C impact requirement from lexer."""
        lex = self.lexer.analyze("桥梁用钢 Q355D t=24mm -20℃冲击≥34J S≤0.025%")
        accepted, tickets = self.guard.filter_candidates(
            source_grade="Q355D",
            candidate_pairs=[
                ("Q355D", 1.0),
                ("S355J2", 0.97),
                ("SM490C", 0.95),
                ("S355JR", 0.94),
                ("Q235B", 0.92),
            ],
            lexer_result=lex,
        )
        accepted_codes = {d.candidate_grade for d in accepted}
        intercepted_codes = {t.candidate_grade for t in tickets}
        self.assertEqual(accepted_codes, {"Q355D", "S355J2", "SM490C"})
        self.assertEqual(intercepted_codes, {"S355JR", "Q235B"})


if __name__ == "__main__":
    unittest.main()

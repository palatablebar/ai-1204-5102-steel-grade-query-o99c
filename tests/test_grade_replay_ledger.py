"""Unit tests for grade_replay_ledger (M7) audit persistence, atomic export, and replay diff."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from steel_grade_query.cli import build_service_bundle
from steel_grade_query.rollout_window_mgr import RolloutSwitchRequest


class TestGradeReplayLedger(unittest.TestCase):
    """Verify WAL audit persistence, atomic JSON snapshot export, and cross-edition replay."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_ledger_")
        self.db_path = Path(self._tmp.name) / "ledger.db"
        self.bundle = build_service_bundle(
            db_path=self.db_path,
            initial_edition_id="GB1591-2008",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_rewrite_and_record_persists_edition_and_tickets(self) -> None:
        """Recording a rewrite persists edition_id, edition_hash, expression, and intercept tickets."""
        result, entry = self.bundle.ledger.rewrite_and_record(
            raw_query="低合金中厚板 Q355B δ=16mm",
            query_id="LED-1",
            edition_id="GB1591-2018",
        )
        self.assertEqual(entry.edition_id, "GB1591-2018")
        self.assertEqual(entry.rewrite_expression, result.best_expression)
        self.assertGreaterEqual(len(entry.intercepted_tickets), 1)

        loaded = self.bundle.ledger.list_entries(edition_id="GB1591-2018")
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].record_id, entry.record_id)
        self.assertEqual(loaded[0].edition_hash, entry.edition_hash)

    def test_atomic_export_snapshot_matches_sha256_receipt(self) -> None:
        """Atomic export produces valid finite JSON with no leftover temp files and matching SHA-256."""
        self.bundle.ledger.rewrite_and_record("SUS304 3.0×1500mm", query_id="EXP-1")
        self.bundle.ledger.rewrite_and_record("Q235B 12mm", query_id="EXP-2")

        export_path = Path(self._tmp.name) / "exports" / "ledger_snapshot.json"
        receipt = self.bundle.ledger.export_snapshot(export_path)
        self.assertTrue(export_path.is_file())
        self.assertEqual(receipt.record_count, 2)

        raw_text = export_path.read_text(encoding="utf-8").rstrip("\n")
        computed = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
        self.assertEqual(receipt.sha256_digest, computed)

        decoded = json.loads(raw_text)
        self.assertEqual(decoded["record_count"], 2)
        self.assertEqual(len(decoded["records"]), 2)
        # Ensure atomic rename left zero temporary files behind.
        leftover_tmps = list(export_path.parent.glob("*.tmp"))
        self.assertEqual(leftover_tmps, [])

    def test_cross_edition_replay_diff_captures_yield_floor_upgrade(self) -> None:
        """Comparing GB1591-2008 vs GB1591-2018 reveals edition-driven accepted/intercepted changes."""
        diff = self.bundle.ledger.compare_editions(
            raw_query="低合金中厚板 Q355B δ=14mm",
            baseline_edition_id="GB1591-2008",
            candidate_edition_id="GB1591-2018",
            query_id="DIFF-1",
        )
        self.assertEqual(diff.baseline_edition_id, "GB1591-2008")
        self.assertEqual(diff.candidate_edition_id, "GB1591-2018")
        # In GB1591-2008, SM490B was 345 MPa (< 355 MPa Q355B) and A572Gr50 was 345 MPa;
        # in GB1591-2018, both aligned to 355 MPa so they become accepted equivalents!
        self.assertIn("SM490B", diff.added_grades)
        self.assertIn("A572Gr50", diff.added_grades)
        self.assertTrue(diff.expression_changed)

    def test_verify_entry_reproducibility_after_active_edition_changes(self) -> None:
        """Old audit entries remain deterministically reproducible even after production edition moves on."""
        _, old_entry = self.bundle.ledger.rewrite_and_record(
            raw_query="桥梁用钢 Q345D δ=20mm",
            query_id="REPRO-1",
        )
        self.assertEqual(old_entry.edition_id, "GB1591-2008")

        # Promote active production edition to GB1591-2018.
        self.bundle.rollout.switch_edition(
            RolloutSwitchRequest(
                target_edition_id="GB1591-2018",
                expected_version=1,
                operator="qa",
                reason="advance production",
            )
        )

        verdict = self.bundle.ledger.verify_entry_reproducibility(old_entry)
        self.assertTrue(verdict["hash_matches"])
        self.assertTrue(verdict["expression_matches"])
        self.assertTrue(verdict["accepted_grades_match"])
        self.assertEqual(verdict["current_active_edition"], "GB1591-2018")

    def test_ledger_filtering_by_edition_id(self) -> None:
        """Ledger listing filters cleanly across multiple recorded editions."""
        self.bundle.ledger.rewrite_and_record("Q345B 12mm", query_id="F1", edition_id="GB1591-2008")
        self.bundle.ledger.rewrite_and_record("Q355B 12mm", query_id="F2", edition_id="GB1591-2018")
        self.bundle.ledger.rewrite_and_record("Q355D 20mm", query_id="F3", edition_id="GB1591-2024-TIGHT")

        self.assertEqual(len(self.bundle.ledger.list_entries()), 3)
        self.assertEqual(len(self.bundle.ledger.list_entries(edition_id="GB1591-2008")), 1)
        self.assertEqual(len(self.bundle.ledger.list_entries(edition_id="GB1591-2024-TIGHT")), 1)

    def test_ledger_persists_across_new_store_reopen(self) -> None:
        """WAL-committed audit entries survive reopening the SQLite database from scratch."""
        _, entry = self.bundle.ledger.rewrite_and_record(
            raw_query="压力容器板 Q345R t=14mm",
            query_id="PERSIST-1",
            edition_id="GB1591-2018",
        )
        reopened = build_service_bundle(db_path=self.db_path)
        entries = reopened.ledger.list_entries(edition_id="GB1591-2018")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].record_id, entry.record_id)


if __name__ == "__main__":
    unittest.main()

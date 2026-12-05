"""Unit tests for smelt_dict_store (M3) covering TRAP-54 version-hash cache invalidation."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from steel_grade_query.core.edition_sqlite import EditionSQLiteStore, load_rules_config
from steel_grade_query.smelt_dict_store import SmeltDictStoreService


class TestSmeltDictStore(unittest.TestCase):
    """Verify SQLite WAL edition snapshots, immutability, and version-hash cache invalidation."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_dict_store_")
        self.db_path = Path(self._tmp.name) / "dict.db"
        self.store = EditionSQLiteStore(self.db_path)
        self.store.seed_from_config(initial_edition_id="GB1591-2008")
        self.service = SmeltDictStoreService(self.store)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_sqlite_wal_mode_active(self) -> None:
        """SQLite backing store initializes cleanly in WAL journal mode."""
        self.assertEqual(self.store.journal_mode(), "wal")

    def test_trap54_cache_invalidates_when_active_edition_switches(self) -> None:
        """TRAP-54: Switching active edition evicts stale cache and serves new metallurgy rules."""
        snap_v1 = self.service.get_active_snapshot()
        self.assertEqual(snap_v1.edition_id, "GB1591-2008")
        self.assertEqual(snap_v1.grades["SM490B"].yield_mpa, 345.0)

        # Second read hits cache.
        snap_v1_again = self.service.get_active_snapshot()
        self.assertEqual(snap_v1_again.edition_hash, snap_v1.edition_hash)
        t1 = self.service.cache_telemetry()
        self.assertEqual(t1.hits, 1)
        self.assertEqual(t1.misses, 1)

        # Advance active pointer in SQLite WAL to GB1591-2018.
        self.store.cas_switch_active_edition(
            target_edition_id="GB1591-2018",
            expected_version=1,
            operator="test",
            reason="upgrade to 2018",
        )

        # Next read MUST evict stale GB1591-2008 snapshot and load GB1591-2018 (SM490B=355 MPa).
        snap_v2 = self.service.get_active_snapshot()
        self.assertEqual(snap_v2.edition_id, "GB1591-2018")
        self.assertNotEqual(snap_v2.edition_hash, snap_v1.edition_hash)
        self.assertEqual(snap_v2.grades["SM490B"].yield_mpa, 355.0)

        t2 = self.service.cache_telemetry()
        self.assertGreaterEqual(t2.evictions, 1)
        self.assertEqual(t2.misses, 2)

    def test_trap54_in_place_payload_revision_changes_hash_and_evicts_cache(self) -> None:
        """TRAP-54: Updating an edition payload changes its SHA-256 hash and invalidates cache."""
        before = self.service.get_edition_snapshot("GB1591-2018")
        old_hash = before.edition_hash
        self.assertEqual(before.grades["Q355B"].yield_mpa, 355.0)

        row = self.store.get_edition_row("GB1591-2018")
        assert row is not None
        revised = copy.deepcopy(row["payload"])
        for g in revised["grades"]:
            if g["code"] == "Q355B":
                g["yield_mpa"] = 360.0
                g["thickness_derating"][0]["yield_mpa"] = 360.0

        new_hash = self.service.register_edition_payload(
            edition_id="GB1591-2018",
            payload=revised,
            published_date=row["published_date"],
            description="revised yield floor",
        )
        self.assertNotEqual(new_hash, old_hash)

        after = self.service.get_edition_snapshot("GB1591-2018")
        self.assertEqual(after.edition_hash, new_hash)
        self.assertEqual(after.grades["Q355B"].yield_mpa, 360.0)
        self.assertGreaterEqual(self.service.cache_telemetry().evictions, 1)

    def test_snapshot_mappings_are_immutable(self) -> None:
        """Returned EditionSnapshot mappings reject external mutation attempts."""
        snap = self.service.get_active_snapshot()
        with self.assertRaises(TypeError):
            snap.grades["FAKE"] = snap.grades["Q345B"]  # type: ignore[index]
        with self.assertRaises(TypeError):
            snap.safety_rules["allow_higher_yield_substitution"] = False  # type: ignore[index]

    def test_thickness_derating_brackets(self) -> None:
        """Yield strength correctly derates across plate thickness brackets."""
        _, spec = self.service.lookup_grade("Q355B", edition_id="GB1591-2018")
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(spec.yield_at_thickness(12.0), 355.0)
        self.assertEqual(spec.yield_at_thickness(24.0), 345.0)
        self.assertEqual(spec.yield_at_thickness(50.0), 335.0)
        self.assertEqual(spec.yield_at_thickness(90.0), 315.0)
        self.assertEqual(spec.yield_at_thickness(180.0), 315.0)

    def test_list_editions_and_manual_invalidation(self) -> None:
        """List all seeded editions and verify explicit cache clear telemetry."""
        editions = self.service.list_editions()
        ids = {item["edition_id"] for item in editions}
        self.assertEqual(ids, {"GB1591-2008", "GB1591-2018", "GB1591-2024-TIGHT"})

        self.service.get_edition_snapshot("GB1591-2008")
        self.service.get_edition_snapshot("GB1591-2018")
        cleared = self.service.invalidate_cache()
        self.assertGreaterEqual(cleared, 2)
        self.assertEqual(self.service.cache_telemetry().cached_keys, ())

        cfg = load_rules_config()
        self.assertIn("editions", cfg)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for standard_crosswalk (M2) covering TRAP-22 order-independent DSU."""

from __future__ import annotations

import itertools
import tempfile
import unittest
from pathlib import Path

from steel_grade_query.core.edition_sqlite import EditionSQLiteStore
from steel_grade_query.smelt_dict_store import SmeltDictStoreService
from steel_grade_query.standard_crosswalk import StandardCrosswalkService


class TestStandardCrosswalk(unittest.TestCase):
    """Verify transitive equivalence class merging and order-independent representatives."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_crosswalk_")
        self.db_path = Path(self._tmp.name) / "crosswalk.db"
        self.store = EditionSQLiteStore(self.db_path)
        self.store.seed_from_config(initial_edition_id="GB1591-2018")
        self.dict_service = SmeltDictStoreService(self.store)
        self.service = StandardCrosswalkService(self.dict_service)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_trap22_edge_permutation_invariance(self) -> None:
        """TRAP-22: Permuting and reversing crosswalk edges produces identical partitions and reps."""
        snapshot = self.dict_service.get_active_snapshot()
        edges = list(snapshot.edges)
        baseline = self.service.build_index_from_edges(snapshot, tuple(edges))

        reversed_edges = tuple(reversed(edges))
        idx_reversed = self.service.build_index_from_edges(snapshot, reversed_edges)
        self.assertEqual(baseline.to_dict(), idx_reversed.to_dict())

        # Swap src/dst on every other edge and rotate list order multiple ways.
        from steel_grade_query.smelt_dict_store import CrosswalkEdgeSpec

        swapped = [
            CrosswalkEdgeSpec(
                src=e.dst if i % 2 == 0 else e.src,
                dst=e.src if i % 2 == 0 else e.dst,
                confidence=e.confidence,
                pmi=e.pmi,
            )
            for i, e in enumerate(edges)
        ]
        for shift in (1, 3, 7, 11):
            rotated = tuple(swapped[shift:] + swapped[:shift])
            idx_rot = self.service.build_index_from_edges(snapshot, rotated)
            self.assertEqual(baseline.clusters, idx_rot.clusters)
            self.assertEqual(dict(baseline.member_to_canonical), dict(idx_rot.member_to_canonical))

    def test_trap22_transitive_bridge_merge_all_orders(self) -> None:
        """TRAP-22: Merging (A,B), (C,D), then bridge (B,C) in all 6 orders yields one class."""
        snapshot = self.dict_service.get_active_snapshot()
        from steel_grade_query.smelt_dict_store import CrosswalkEdgeSpec

        chain_edges = [
            CrosswalkEdgeSpec("06Cr19Ni10", "SUS304", 0.99, 3.2),
            CrosswalkEdgeSpec("AISI304", "1.4301", 0.97, 2.9),
            CrosswalkEdgeSpec("SUS304", "AISI304", 0.98, 3.1),
        ]
        canonical_sets = set()
        for perm in itertools.permutations(chain_edges):
            idx = self.service.build_index_from_edges(snapshot, tuple(perm))
            cluster = idx.cluster_of("1.4301")
            self.assertIsNotNone(cluster)
            assert cluster is not None
            canonical_sets.add((cluster.canonical_representative, cluster.members))

        self.assertEqual(len(canonical_sets), 1)
        rep, members = next(iter(canonical_sets))
        self.assertEqual(rep, "06Cr19Ni10")
        self.assertEqual(members, ("06Cr19Ni10", "1.4301", "AISI304", "SUS304"))

    def test_canonical_election_prefers_gb_and_higher_yield(self) -> None:
        """Under GB1591-2018, Q355B outranks Q345B, S355JR, A572Gr50, and SM490B."""
        for member in ("Q355B", "S355JR", "A572Gr50", "SM490B"):
            self.assertEqual(self.service.resolve_canonical(member), "Q355B")

    def test_expand_equivalents_hop_distance_and_confidence(self) -> None:
        """Weighted BFS expansion computes deterministic hop distances and decaying confidence."""
        snap, index, candidates = self.service.expand_equivalents("Q355D")
        self.assertEqual(snap.edition_id, "GB1591-2018")
        self.assertEqual(index.canonical_of("Q355D"), "Q355D")

        by_code = {c.code: c for c in candidates}
        self.assertEqual(by_code["Q355D"].hop_distance, 0)
        self.assertEqual(by_code["S355J2"].hop_distance, 1)
        self.assertEqual(by_code["SM490C"].hop_distance, 2)
        self.assertGreater(by_code["S355J2"].path_confidence, by_code["SM490C"].path_confidence)

    def test_unknown_grade_returns_empty_candidates(self) -> None:
        """Querying an absent grade returns None canonical and empty expansion safely."""
        self.assertIsNone(self.service.resolve_canonical("NONEXISTENT99"))
        _, _, candidates = self.service.expand_equivalents("NONEXISTENT99")
        self.assertEqual(candidates, ())

    def test_edition_specific_crosswalk_isolation(self) -> None:
        """Switching explicit edition_id reflects that edition's distinct crosswalk topology."""
        _, idx_2008 = self.service.get_index(edition_id="GB1591-2008")
        _, idx_2024 = self.service.get_index(edition_id="GB1591-2024-TIGHT")
        self.assertNotEqual(idx_2008.edition_hash, idx_2024.edition_hash)
        self.assertIsNotNone(idx_2008.cluster_of("Q345D"))
        self.assertIsNone(idx_2024.cluster_of("Q345D"))
        self.assertIsNotNone(idx_2024.cluster_of("Q355D"))


if __name__ == "__main__":
    unittest.main()

"""Public service facade for edition-scoped cross-standard equivalence resolution."""

from __future__ import annotations

from steel_grade_query.smelt_dict_store.contracts import CrosswalkEdgeSpec, EditionSnapshot
from steel_grade_query.smelt_dict_store.service import SmeltDictStoreService
from steel_grade_query.standard_crosswalk.contracts import (
    CrosswalkIndex,
    EquivalenceCandidate,
)
from steel_grade_query.standard_crosswalk.equivalencer import (
    build_crosswalk_index,
    expand_weighted_candidates,
)


class StandardCrosswalkService:
    """Resolves cross-standard steel equivalence classes with hash-synced cache."""

    def __init__(self, dict_service: SmeltDictStoreService) -> None:
        self._dict_service = dict_service
        self._cached_key: tuple[str, str] | None = None
        self._cached_index: CrosswalkIndex | None = None

    def get_index(self, edition_id: str | None = None) -> tuple[EditionSnapshot, CrosswalkIndex]:
        """Return the EditionSnapshot and synchronized order-independent CrosswalkIndex."""
        snapshot = (
            self._dict_service.get_edition_snapshot(edition_id)
            if edition_id is not None
            else self._dict_service.get_active_snapshot()
        )
        key = snapshot.cache_key()
        if self._cached_key == key and self._cached_index is not None:
            return snapshot, self._cached_index
        index = build_crosswalk_index(snapshot)
        self._cached_key = key
        self._cached_index = index
        return snapshot, index

    def build_index_from_edges(
        self,
        snapshot: EditionSnapshot,
        edges: tuple[CrosswalkEdgeSpec, ...],
    ) -> CrosswalkIndex:
        """Build a standalone CrosswalkIndex for a supplied edge sequence (permutation tests)."""
        return build_crosswalk_index(snapshot, edges_override=edges)

    def resolve_canonical(
        self,
        grade_code: str,
        edition_id: str | None = None,
    ) -> str | None:
        """Return the canonical standard representative for grade_code in the target edition."""
        _, index = self.get_index(edition_id=edition_id)
        return index.canonical_of(grade_code)

    def expand_equivalents(
        self,
        grade_code: str,
        edition_id: str | None = None,
    ) -> tuple[EditionSnapshot, CrosswalkIndex, tuple[EquivalenceCandidate, ...]]:
        """Expand all cross-standard equivalents reachable from grade_code."""
        snapshot, index = self.get_index(edition_id=edition_id)
        candidates = expand_weighted_candidates(grade_code, snapshot, index)
        return snapshot, index, candidates

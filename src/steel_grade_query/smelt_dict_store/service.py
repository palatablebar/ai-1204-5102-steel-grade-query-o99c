"""Public service facade for versioned smelting specification dictionary snapshots."""

from __future__ import annotations

from typing import Any

from steel_grade_query.core.edition_sqlite import EditionSQLiteStore
from steel_grade_query.smelt_dict_store.catalog_repo import VersionedSnapshotCache
from steel_grade_query.smelt_dict_store.contracts import (
    CacheTelemetry,
    EditionSnapshot,
    GradeSpec,
)


class SmeltDictStoreService:
    """Manages SQLite WAL edition snapshots with version-hash cache invalidation."""

    def __init__(self, store: EditionSQLiteStore, cache_capacity: int = 8) -> None:
        self._store = store
        self._cache = VersionedSnapshotCache(store=store, max_entries=cache_capacity)

    def get_active_snapshot(self) -> EditionSnapshot:
        """Fetch the currently active edition snapshot (auto-evicts on version/hash change)."""
        return self._cache.load_active_snapshot()

    def get_edition_snapshot(self, edition_id: str) -> EditionSnapshot:
        """Fetch a specific edition snapshot by ID with integrity hash verification."""
        return self._cache.load_edition_by_id(edition_id)

    def lookup_grade(
        self,
        grade_code: str,
        edition_id: str | None = None,
    ) -> tuple[EditionSnapshot, GradeSpec | None]:
        """Resolve a grade specification under the active or explicitly requested edition."""
        snapshot = (
            self.get_edition_snapshot(edition_id)
            if edition_id is not None
            else self.get_active_snapshot()
        )
        return snapshot, snapshot.get_grade(grade_code)

    def register_edition_payload(
        self,
        edition_id: str,
        payload: dict[str, Any],
        published_date: str = "",
        description: str = "",
    ) -> str:
        """Persist a new or updated edition payload into SQLite WAL and return its SHA-256 hash."""
        return self._store.upsert_edition(
            edition_id=edition_id,
            payload=payload,
            published_date=published_date,
            description=description,
        )

    def list_editions(self) -> list[dict[str, Any]]:
        """List metadata of all editions stored in SQLite WAL."""
        return self._store.list_editions()

    def invalidate_cache(self) -> int:
        """Force eviction of all cached edition snapshots."""
        return self._cache.invalidate_all()

    def cache_telemetry(self) -> CacheTelemetry:
        """Return cache hit/miss/eviction statistics."""
        return self._cache.telemetry()

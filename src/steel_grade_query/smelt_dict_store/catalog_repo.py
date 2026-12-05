"""SQLite WAL snapshot materializer and version-hash-keyed immutable cache."""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

from steel_grade_query.core.edition_sqlite import EditionSQLiteStore, compute_canonical_hash
from steel_grade_query.smelt_dict_store.contracts import (
    CacheTelemetry,
    CrosswalkEdgeSpec,
    EditionSnapshot,
    GradeSpec,
    ThicknessYieldPoint,
    freeze_mapping,
)


def materialize_snapshot(
    edition_row: dict[str, Any],
    lock_version: int,
) -> EditionSnapshot:
    """Parse a SQLite edition row into an immutable EditionSnapshot and verify its hash."""
    payload = edition_row["payload"]
    expected_hash = str(edition_row["edition_hash"])
    computed_hash = compute_canonical_hash(payload)
    if computed_hash != expected_hash:
        raise ValueError(
            f"Edition hash integrity mismatch for {edition_row['edition_id']}: "
            f"stored={expected_hash[:12]} computed={computed_hash[:12]}"
        )

    grades_map: dict[str, GradeSpec] = {}
    for raw_grade in payload.get("grades", []):
        derating_points = tuple(
            sorted(
                (
                    ThicknessYieldPoint(
                        max_mm=float(pt["max_mm"]),
                        yield_mpa=float(pt["yield_mpa"]),
                    )
                    for pt in raw_grade.get("thickness_derating", [])
                ),
                key=lambda p: p.max_mm,
            )
        )
        spec = GradeSpec(
            code=str(raw_grade["code"]),
            standard=str(raw_grade["standard"]).upper(),
            alloy_family=str(raw_grade["alloy_family"]),
            yield_mpa=float(raw_grade["yield_mpa"]),
            tensile_min_mpa=float(raw_grade["tensile_min_mpa"]),
            impact_temp_c=float(raw_grade["impact_temp_c"]),
            impact_joules=float(raw_grade["impact_joules"]),
            max_c=float(raw_grade["max_c"]),
            max_s=float(raw_grade["max_s"]),
            max_p=float(raw_grade["max_p"]),
            max_ceq=float(raw_grade["max_ceq"]),
            thickness_derating=derating_points,
            mill_availability=float(raw_grade.get("mill_availability", 0.9)),
        )
        grades_map[spec.code] = spec

    edges: list[CrosswalkEdgeSpec] = []
    for raw_edge in payload.get("crosswalk_edges", []):
        src = str(raw_edge["src"])
        dst = str(raw_edge["dst"])
        if src in grades_map and dst in grades_map:
            edges.append(
                CrosswalkEdgeSpec(
                    src=src,
                    dst=dst,
                    confidence=float(raw_edge.get("confidence", 0.8)),
                    pmi=float(raw_edge.get("pmi", 1.5)),
                )
            )

    std_priority = {
        str(k).upper(): int(v)
        for k, v in (payload.get("standard_priority") or {"GB": 1, "EN": 2, "ASTM": 3, "JIS": 4}).items()
    }
    safety_rules = dict(payload.get("safety_rules") or {})

    return EditionSnapshot(
        edition_id=str(edition_row["edition_id"]),
        edition_hash=expected_hash,
        lock_version=int(lock_version),
        published_date=str(edition_row.get("published_date", "")),
        description=str(edition_row.get("description", "")),
        standard_priority=freeze_mapping(std_priority),
        safety_rules=freeze_mapping(safety_rules),
        grades=freeze_mapping(grades_map),
        edges=tuple(edges),
    )


class VersionedSnapshotCache:
    """LRU cache strictly keyed by (edition_id, edition_hash) with active-pointer eviction."""

    def __init__(self, store: EditionSQLiteStore, max_entries: int = 8) -> None:
        self._store = store
        self._max_entries = max(1, int(max_entries))
        self._cache: OrderedDict[tuple[str, str], EditionSnapshot] = OrderedDict()
        self._last_active_key: tuple[str, str] | None = None
        self._hits = 0
        self._misses = 0
        self._evictions = 0

    def load_active_snapshot(self) -> EditionSnapshot:
        """Load the current active edition snapshot, invalidating stale cache on pointer change."""
        active_state = self._store.get_active_state()
        edition_id = str(active_state["active_edition_id"])
        edition_hash = str(active_state["active_edition_hash"])
        lock_version = int(active_state["lock_version"])
        key = (edition_id, edition_hash)

        # Invalidate stale cached entries whenever the active edition or its hash changes.
        if self._last_active_key is not None and self._last_active_key != key:
            self._evict_stale_entries(keep_key=key)

        self._last_active_key = key
        cached = self._cache.get(key)
        if cached is not None and cached.lock_version == lock_version:
            self._hits += 1
            self._cache.move_to_end(key)
            return cached

        self._misses += 1
        row = self._store.get_edition_row(edition_id)
        if row is None:
            raise KeyError(f"Active edition {edition_id} missing from SQLite store")
        if str(row["edition_hash"]) != edition_hash:
            # Re-sync hash directly from edition row if edition payload was updated in place.
            edition_hash = str(row["edition_hash"])
            key = (edition_id, edition_hash)
            self._last_active_key = key
        snapshot = materialize_snapshot(row, lock_version=lock_version)
        self._put(key, snapshot)
        return snapshot

    def load_edition_by_id(self, edition_id: str) -> EditionSnapshot:
        """Load a specific edition snapshot by ID, always validating its current SQLite hash."""
        row = self._store.get_edition_row(edition_id)
        if row is None:
            raise KeyError(f"Edition not found: {edition_id}")
        edition_hash = str(row["edition_hash"])
        active_state = self._store.get_active_state()
        lock_ver = (
            int(active_state["lock_version"])
            if active_state["active_edition_id"] == edition_id
            else 0
        )
        key = (edition_id, edition_hash)
        # Purge older hashes for the same edition_id if content was updated.
        stale_same_id = [k for k in list(self._cache.keys()) if k[0] == edition_id and k[1] != edition_hash]
        for stale_key in stale_same_id:
            del self._cache[stale_key]
            self._evictions += 1

        cached = self._cache.get(key)
        if cached is not None and cached.lock_version == lock_ver:
            self._hits += 1
            self._cache.move_to_end(key)
            return cached

        self._misses += 1
        snapshot = materialize_snapshot(row, lock_version=lock_ver)
        self._put(key, snapshot)
        return snapshot

    def invalidate_all(self) -> int:
        """Explicitly clear all cached snapshots and return evicted entry count."""
        count = len(self._cache)
        self._cache.clear()
        self._evictions += count
        return count

    def telemetry(self) -> CacheTelemetry:
        """Return cache hit/miss/eviction counters and active cache keys."""
        active_str = (
            f"{self._last_active_key[0]}@{self._last_active_key[1][:12]}"
            if self._last_active_key is not None
            else ""
        )
        return CacheTelemetry(
            hits=self._hits,
            misses=self._misses,
            evictions=self._evictions,
            cached_keys=tuple(f"{eid}@{eh[:12]}" for eid, eh in self._cache.keys()),
            active_cache_key=active_str,
        )

    def _evict_stale_entries(self, keep_key: tuple[str, str]) -> None:
        for existing_key in list(self._cache.keys()):
            if existing_key != keep_key:
                del self._cache[existing_key]
                self._evictions += 1

    def _put(self, key: tuple[str, str], snapshot: EditionSnapshot) -> None:
        if key in self._cache:
            self._cache.move_to_end(key)
        self._cache[key] = snapshot
        while len(self._cache) > self._max_entries:
            self._cache.popitem(last=False)
            self._evictions += 1

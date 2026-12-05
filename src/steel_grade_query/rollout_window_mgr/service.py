"""Public service facade for edition rollout switching and safe batch evaluation."""

from __future__ import annotations

from typing import Any, Sequence

from steel_grade_query.core.edition_sqlite import EditionSQLiteStore
from steel_grade_query.rollout_window_mgr.contracts import (
    EvalQuerySample,
    RolloutEvalReport,
    RolloutGatePolicy,
    RolloutStateView,
    RolloutSwitchRequest,
)
from steel_grade_query.rollout_window_mgr.window_controller import (
    assign_traffic_edition,
    evaluate_rollout_batch,
)
from steel_grade_query.smelt_dict_store.service import SmeltDictStoreService


class RolloutWindowMgrService:
    """Controls dictionary edition promotion via SQLite WAL CAS locks and eval gates."""

    def __init__(
        self,
        store: EditionSQLiteStore,
        dict_service: SmeltDictStoreService,
    ) -> None:
        self._store = store
        self._dict_service = dict_service

    def get_rollout_state(self) -> RolloutStateView:
        """Read current active/canary edition state and lock_version from SQLite WAL."""
        raw = self._store.get_active_state()
        return RolloutStateView(
            active_edition_id=str(raw["active_edition_id"]),
            active_edition_hash=str(raw["active_edition_hash"]),
            canary_edition_id=raw["canary_edition_id"],
            canary_ratio=float(raw["canary_ratio"]),
            lock_version=int(raw["lock_version"]),
            updated_by=str(raw["updated_by"]),
            updated_at=str(raw["updated_at"]),
            reason=str(raw["reason"]),
        )

    def switch_edition(self, request: RolloutSwitchRequest) -> RolloutStateView:
        """Advance active edition with CAS optimistic locking and immediately refresh dict cache."""
        updated = self._store.cas_switch_active_edition(
            target_edition_id=request.target_edition_id,
            expected_version=request.expected_version,
            operator=request.operator,
            reason=request.reason,
            canary_edition_id=request.canary_edition_id,
            canary_ratio=request.canary_ratio,
        )
        # Immediately pull the newly activated snapshot to trigger stale cache eviction.
        self._dict_service.get_active_snapshot()
        return RolloutStateView(
            active_edition_id=str(updated["active_edition_id"]),
            active_edition_hash=str(updated["active_edition_hash"]),
            canary_edition_id=updated["canary_edition_id"],
            canary_ratio=float(updated["canary_ratio"]),
            lock_version=int(updated["lock_version"]),
            updated_by=str(updated["updated_by"]),
            updated_at=str(updated["updated_at"]),
            reason=str(updated["reason"]),
        )

    def evaluate_samples(
        self,
        edition_id: str,
        samples: Sequence[EvalQuerySample],
        k: int = 4,
        policy: RolloutGatePolicy | None = None,
    ) -> RolloutEvalReport:
        """Evaluate query rewrite recall/MRR/NDCG/safety metrics without zero-division faults."""
        return evaluate_rollout_batch(
            edition_id=edition_id,
            samples=samples,
            k=k,
            policy=policy,
        )

    def route_edition_for_query(self, query_key: str) -> str:
        """Deterministically choose active or canary edition for a given query key."""
        state = self.get_rollout_state()
        return assign_traffic_edition(
            query_key=query_key,
            active_edition_id=state.active_edition_id,
            canary_edition_id=state.canary_edition_id,
            canary_ratio=state.canary_ratio,
        )

    def list_history(self, limit: int = 25) -> list[dict[str, Any]]:
        """Retrieve rollout transition audit log."""
        return self._store.list_rollout_history(limit=limit)

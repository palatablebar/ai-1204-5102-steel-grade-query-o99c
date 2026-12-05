"""Public service facade for audit ledger persistence, atomic export, and replay diff."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from steel_grade_query.beam_rewrite_engine.contracts import BeamConfig, RewriteResult
from steel_grade_query.beam_rewrite_engine.service import BeamRewriteEngineService
from steel_grade_query.core.edition_sqlite import EditionSQLiteStore
from steel_grade_query.grade_replay_ledger.audit_recorder import (
    build_audit_entry,
    compute_edition_diff,
    export_ledger_atomic,
    fetch_audit_entries,
    persist_audit_entry,
)
from steel_grade_query.grade_replay_ledger.contracts import (
    EditionReplayDiff,
    LedgerExportReceipt,
    ReplayAuditEntry,
)
from steel_grade_query.rollout_window_mgr.service import RolloutWindowMgrService
from steel_grade_query.smelt_dict_store.service import SmeltDictStoreService


class GradeReplayLedgerService:
    """Persists rewrite audit entries, exports atomic snapshots, and replays across editions."""

    def __init__(
        self,
        store: EditionSQLiteStore,
        rewrite_service: BeamRewriteEngineService,
        rollout_service: RolloutWindowMgrService,
        dict_service: SmeltDictStoreService,
    ) -> None:
        self._store = store
        self._rewrite = rewrite_service
        self._rollout = rollout_service
        self._dict_service = dict_service

    def record_rewrite(self, result: RewriteResult) -> ReplayAuditEntry:
        """Persist a RewriteResult into SQLite WAL audit ledger and return its entry."""
        entry = build_audit_entry(result)
        persist_audit_entry(self._store, entry)
        return entry

    def rewrite_and_record(
        self,
        raw_query: str,
        query_id: str | None = None,
        edition_id: str | None = None,
        config: BeamConfig | None = None,
    ) -> tuple[RewriteResult, ReplayAuditEntry]:
        """Run end-to-end query rewrite under active/explicit edition and record audit trail."""
        result = self._rewrite.rewrite_query(
            raw_query=raw_query,
            query_id=query_id,
            edition_id=edition_id,
            config=config,
        )
        entry = self.record_rewrite(result)
        return result, entry

    def list_entries(
        self,
        edition_id: str | None = None,
        limit: int = 100,
    ) -> list[ReplayAuditEntry]:
        """List persisted audit entries, optionally scoped to one edition."""
        return fetch_audit_entries(self._store, edition_id=edition_id, limit=limit)

    def export_snapshot(
        self,
        output_path: str | Path,
        edition_id: str | None = None,
        limit: int = 500,
    ) -> LedgerExportReceipt:
        """Atomically export audit ledger entries to a JSON snapshot file."""
        return export_ledger_atomic(
            store=self._store,
            output_path=output_path,
            edition_id=edition_id,
            limit=limit,
        )

    def compare_editions(
        self,
        raw_query: str,
        baseline_edition_id: str,
        candidate_edition_id: str,
        query_id: str | None = None,
    ) -> EditionReplayDiff:
        """Re-execute the same procurement query on two editions to verify deterministic drift."""
        baseline = self._rewrite.rewrite_query(
            raw_query=raw_query,
            query_id=query_id,
            edition_id=baseline_edition_id,
        )
        candidate = self._rewrite.rewrite_query(
            raw_query=raw_query,
            query_id=query_id,
            edition_id=candidate_edition_id,
        )
        return compute_edition_diff(baseline=baseline, candidate=candidate)

    def verify_entry_reproducibility(self, entry: ReplayAuditEntry) -> dict[str, Any]:
        """Deterministically re-run a persisted ledger entry and verify exact expression match."""
        # Confirm edition exists in dict store and hash matches recorded hash.
        snap = self._dict_service.get_edition_snapshot(entry.edition_id)
        replayed = self._rewrite.rewrite_query(
            raw_query=entry.raw_query,
            query_id=entry.query_id,
            edition_id=entry.edition_id,
        )
        active = self._rollout.get_rollout_state()
        return {
            "record_id": entry.record_id,
            "edition_id": entry.edition_id,
            "hash_matches": snap.edition_hash == entry.edition_hash,
            "expression_matches": replayed.best_expression == entry.rewrite_expression,
            "accepted_grades_match": list(replayed.accepted_grades) == list(entry.accepted_grades),
            "current_active_edition": active.active_edition_id,
        }

"""SQLite WAL audit recorder, atomic JSON exporter, and cross-edition diff engine."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from steel_grade_query.beam_rewrite_engine.contracts import RewriteResult
from steel_grade_query.core.edition_sqlite import EditionSQLiteStore, atomic_write_json
from steel_grade_query.grade_replay_ledger.contracts import (
    EditionReplayDiff,
    LedgerExportReceipt,
    ReplayAuditEntry,
)


def build_audit_entry(result: RewriteResult, created_at: str | None = None) -> ReplayAuditEntry:
    """Create a deterministic ReplayAuditEntry from a RewriteResult."""
    ts = created_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    key_material = (
        f"{result.query_id}|{result.edition_id}|{result.edition_hash}|"
        f"{result.lock_version}|{result.best_expression}"
    ).encode("utf-8")
    record_id = f"AUD-{hashlib.sha256(key_material).hexdigest()[:14].upper()}"
    tickets = tuple(ticket.to_dict() for ticket in result.intercepted_tickets)
    return ReplayAuditEntry(
        record_id=record_id,
        query_id=result.query_id,
        raw_query=result.raw_query,
        edition_id=result.edition_id,
        edition_hash=result.edition_hash,
        lock_version=result.lock_version,
        rewrite_expression=result.best_expression,
        accepted_grades=result.accepted_grades,
        intercepted_tickets=tickets,
        beam_score=result.best_score,
        created_at=ts,
    )


def persist_audit_entry(store: EditionSQLiteStore, entry: ReplayAuditEntry) -> None:
    """Write ReplayAuditEntry to SQLite WAL replay_ledger table."""
    store.insert_replay_record(entry.to_dict())


def fetch_audit_entries(
    store: EditionSQLiteStore,
    edition_id: str | None = None,
    limit: int = 100,
) -> list[ReplayAuditEntry]:
    """Read audit entries from SQLite WAL into frozen ReplayAuditEntry objects."""
    raw_rows = store.list_replay_records(edition_id=edition_id, limit=limit)
    entries: list[ReplayAuditEntry] = []
    for row in raw_rows:
        entries.append(
            ReplayAuditEntry(
                record_id=str(row["record_id"]),
                query_id=str(row["query_id"]),
                raw_query=str(row["raw_query"]),
                edition_id=str(row["edition_id"]),
                edition_hash=str(row["edition_hash"]),
                lock_version=int(row["lock_version"]),
                rewrite_expression=str(row["rewrite_expression"]),
                accepted_grades=tuple(str(g) for g in row["accepted_grades"]),
                intercepted_tickets=tuple(row["intercepted_tickets"]),
                beam_score=float(row["beam_score"]),
                created_at=str(row["created_at"]),
            )
        )
    return entries


def export_ledger_atomic(
    store: EditionSQLiteStore,
    output_path: str | Path,
    edition_id: str | None = None,
    limit: int = 500,
) -> LedgerExportReceipt:
    """Export audit records atomically to JSON with SHA-256 content receipt."""
    entries = fetch_audit_entries(store=store, edition_id=edition_id, limit=limit)
    active_state = store.get_active_state()
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "exported_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "active_state": active_state,
        "edition_filter": edition_id,
        "record_count": len(entries),
        "records": [entry.to_dict() for entry in entries],
    }
    digest = atomic_write_json(output_path, payload)
    return LedgerExportReceipt(
        output_path=str(Path(output_path)),
        sha256_digest=digest,
        record_count=len(entries),
        edition_filter=edition_id,
    )


def compute_edition_diff(
    baseline: RewriteResult,
    candidate: RewriteResult,
) -> EditionReplayDiff:
    """Compare deterministic rewrite outputs for the same query across two editions."""
    base_set = set(baseline.accepted_grades)
    cand_set = set(candidate.accepted_grades)
    base_int = sorted({t.candidate_grade for t in baseline.intercepted_tickets})
    cand_int = sorted({t.candidate_grade for t in candidate.intercepted_tickets})
    newly_int = sorted(set(cand_int) - set(base_int))
    return EditionReplayDiff(
        raw_query=baseline.raw_query,
        baseline_edition_id=baseline.edition_id,
        candidate_edition_id=candidate.edition_id,
        baseline_expression=baseline.best_expression,
        candidate_expression=candidate.best_expression,
        baseline_accepted=baseline.accepted_grades,
        candidate_accepted=candidate.accepted_grades,
        added_grades=tuple(sorted(cand_set - base_set)),
        removed_grades=tuple(sorted(base_set - cand_set)),
        baseline_intercepted_grades=tuple(base_int),
        candidate_intercepted_grades=tuple(cand_int),
        newly_intercepted_grades=tuple(newly_int),
        expression_changed=baseline.best_expression != candidate.best_expression,
    )

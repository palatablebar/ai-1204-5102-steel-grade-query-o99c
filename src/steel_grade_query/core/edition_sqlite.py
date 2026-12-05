"""SQLite WAL edition repository, CAS rollout state, and atomic JSON persistence."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class OptimisticLockConflictError(RuntimeError):
    """Raised when an edition rollout transition encounters a stale lock_version."""

    def __init__(
        self,
        expected_version: int,
        actual_version: int,
        current_edition_id: str,
    ) -> None:
        self.expected_version = expected_version
        self.actual_version = actual_version
        self.current_edition_id = current_edition_id
        super().__init__(
            f"Optimistic lock conflict: expected version {expected_version}, "
            f"actual version {actual_version} (active edition={current_edition_id})"
        )


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def compute_canonical_hash(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest over canonical JSON representation."""
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def atomic_write_json(target_path: str | Path, payload: dict[str, Any]) -> str:
    """Atomically write finite-only JSON to disk via temp file + fsync + replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    )
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(dest.parent),
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(serialized)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return digest


def default_config_path() -> Path:
    """Resolve the default metallurgy rules JSON configuration path."""
    env_path = os.environ.get("STEEL_QUERY_CONFIG_PATH")
    if env_path:
        candidate = Path(env_path)
        if candidate.is_file():
            return candidate
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / "configs" / "metallurgy_rules.json"


def load_rules_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load and validate the metallurgy rules JSON configuration."""
    path = Path(config_path) if config_path is not None else default_config_path()
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or "editions" not in data:
        raise ValueError(f"Invalid metallurgy rules config: {path}")
    return data


class EditionSQLiteStore:
    """SQLite WAL backing store shared cleanly across edition, rollout, and ledger layers."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS editions (
                    edition_id TEXT PRIMARY KEY,
                    edition_hash TEXT NOT NULL,
                    published_date TEXT NOT NULL,
                    description TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rollout_state (
                    state_key TEXT PRIMARY KEY,
                    active_edition_id TEXT NOT NULL,
                    active_edition_hash TEXT NOT NULL,
                    canary_edition_id TEXT,
                    canary_ratio REAL NOT NULL DEFAULT 0.0,
                    lock_version INTEGER NOT NULL DEFAULT 1,
                    updated_by TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    FOREIGN KEY (active_edition_id) REFERENCES editions(edition_id)
                );

                CREATE TABLE IF NOT EXISTS rollout_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    from_edition_id TEXT,
                    to_edition_id TEXT NOT NULL,
                    to_edition_hash TEXT NOT NULL,
                    lock_version INTEGER NOT NULL,
                    operator TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS replay_ledger (
                    record_id TEXT PRIMARY KEY,
                    query_id TEXT NOT NULL,
                    raw_query TEXT NOT NULL,
                    edition_id TEXT NOT NULL,
                    edition_hash TEXT NOT NULL,
                    lock_version INTEGER NOT NULL,
                    rewrite_expression TEXT NOT NULL,
                    accepted_grades_json TEXT NOT NULL,
                    intercepted_tickets_json TEXT NOT NULL,
                    beam_score REAL NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_replay_edition
                    ON replay_ledger(edition_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_replay_query
                    ON replay_ledger(query_id, edition_id);
                """
            )

    def journal_mode(self) -> str:
        """Inspect active SQLite journal mode (expected: wal)."""
        with self.connection() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else "unknown"

    def upsert_edition(
        self,
        edition_id: str,
        payload: dict[str, Any],
        published_date: str = "",
        description: str = "",
    ) -> str:
        """Insert or update an edition snapshot and return its canonical SHA-256 hash."""
        edition_hash = compute_canonical_hash(payload)
        payload_json = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO editions (
                    edition_id, edition_hash, published_date, description, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(edition_id) DO UPDATE SET
                    edition_hash = excluded.edition_hash,
                    published_date = excluded.published_date,
                    description = excluded.description,
                    payload_json = excluded.payload_json,
                    created_at = excluded.created_at
                """,
                (edition_id, edition_hash, published_date, description, payload_json, now),
            )
            conn.execute(
                """
                UPDATE rollout_state
                SET active_edition_hash = ?
                WHERE state_key = 'active' AND active_edition_id = ?
                """,
                (edition_hash, edition_id),
            )
            conn.execute("COMMIT;")
        return edition_hash

    def seed_from_config(
        self,
        config_path: str | Path | None = None,
        initial_edition_id: str | None = None,
    ) -> dict[str, Any]:
        """Seed all editions from JSON config and ensure an active rollout pointer exists."""
        config = load_rules_config(config_path)
        edition_hashes: dict[str, str] = {}
        for edition in config.get("editions", []):
            eid = str(edition["edition_id"])
            payload = {
                "edition_id": eid,
                "published_date": str(edition.get("published_date", "")),
                "description": str(edition.get("description", "")),
                "standard_priority": config.get("standard_priority", {}),
                "safety_rules": config.get("safety_rules", {}),
                "grades": edition.get("grades", []),
                "crosswalk_edges": edition.get("crosswalk_edges", []),
            }
            edition_hashes[eid] = self.upsert_edition(
                edition_id=eid,
                payload=payload,
                published_date=payload["published_date"],
                description=payload["description"],
            )

        target_active = initial_edition_id or str(config.get("default_edition", ""))
        if target_active not in edition_hashes:
            if not edition_hashes:
                raise ValueError("No editions defined in metallurgy rules config")
            target_active = sorted(edition_hashes)[0]

        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            existing = conn.execute(
                "SELECT state_key FROM rollout_state WHERE state_key = 'active'"
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO rollout_state (
                        state_key, active_edition_id, active_edition_hash,
                        canary_edition_id, canary_ratio, lock_version,
                        updated_by, updated_at, reason
                    ) VALUES ('active', ?, ?, NULL, 0.0, 1, 'system-seed', ?, 'initial seed')
                    """,
                    (target_active, edition_hashes[target_active], now),
                )
                conn.execute(
                    """
                    INSERT INTO rollout_history (
                        from_edition_id, to_edition_id, to_edition_hash,
                        lock_version, operator, reason, created_at
                    ) VALUES (NULL, ?, ?, 1, 'system-seed', 'initial seed', ?)
                    """,
                    (target_active, edition_hashes[target_active], now),
                )
            conn.execute("COMMIT;")
        return {
            "seeded_editions": edition_hashes,
            "active_state": self.get_active_state(),
        }

    def get_edition_row(self, edition_id: str) -> dict[str, Any] | None:
        """Fetch raw edition metadata and decoded JSON payload."""
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT edition_id, edition_hash, published_date, description, payload_json, created_at
                FROM editions WHERE edition_id = ?
                """,
                (edition_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "edition_id": str(row["edition_id"]),
            "edition_hash": str(row["edition_hash"]),
            "published_date": str(row["published_date"]),
            "description": str(row["description"]),
            "payload": json.loads(row["payload_json"]),
            "created_at": str(row["created_at"]),
        }

    def list_editions(self) -> list[dict[str, Any]]:
        """List all stored metallurgical dictionary editions."""
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT edition_id, edition_hash, published_date, description, created_at
                FROM editions ORDER BY published_date ASC, edition_id ASC
                """
            ).fetchall()
        return [
            {
                "edition_id": str(r["edition_id"]),
                "edition_hash": str(r["edition_hash"]),
                "published_date": str(r["published_date"]),
                "description": str(r["description"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    def get_active_state(self) -> dict[str, Any]:
        """Read current active edition pointer and optimistic lock version."""
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT active_edition_id, active_edition_hash, canary_edition_id,
                       canary_ratio, lock_version, updated_by, updated_at, reason
                FROM rollout_state WHERE state_key = 'active'
                """
            ).fetchone()
        if row is None:
            raise LookupError("No active edition state initialized in SQLite store")
        return {
            "active_edition_id": str(row["active_edition_id"]),
            "active_edition_hash": str(row["active_edition_hash"]),
            "canary_edition_id": row["canary_edition_id"],
            "canary_ratio": float(row["canary_ratio"]),
            "lock_version": int(row["lock_version"]),
            "updated_by": str(row["updated_by"]),
            "updated_at": str(row["updated_at"]),
            "reason": str(row["reason"]),
        }

    def cas_switch_active_edition(
        self,
        target_edition_id: str,
        expected_version: int,
        operator: str = "operator",
        reason: str = "manual switch",
        canary_edition_id: str | None = None,
        canary_ratio: float = 0.0,
    ) -> dict[str, Any]:
        """Atomically advance the active edition using Compare-And-Swap on lock_version."""
        if not 0.0 <= canary_ratio <= 1.0:
            raise ValueError(f"canary_ratio must be in [0.0, 1.0], got {canary_ratio}")
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                target_row = conn.execute(
                    "SELECT edition_id, edition_hash FROM editions WHERE edition_id = ?",
                    (target_edition_id,),
                ).fetchone()
                if target_row is None:
                    raise KeyError(f"Target edition not found: {target_edition_id}")
                if canary_edition_id is not None:
                    canary_row = conn.execute(
                        "SELECT edition_id FROM editions WHERE edition_id = ?",
                        (canary_edition_id,),
                    ).fetchone()
                    if canary_row is None:
                        raise KeyError(f"Canary edition not found: {canary_edition_id}")

                cur_row = conn.execute(
                    """
                    SELECT active_edition_id, lock_version
                    FROM rollout_state WHERE state_key = 'active'
                    """
                ).fetchone()
                if cur_row is None:
                    raise LookupError("Active rollout state missing")
                actual_version = int(cur_row["lock_version"])
                from_edition_id = str(cur_row["active_edition_id"])
                if actual_version != expected_version:
                    raise OptimisticLockConflictError(
                        expected_version=expected_version,
                        actual_version=actual_version,
                        current_edition_id=from_edition_id,
                    )

                new_version = actual_version + 1
                target_hash = str(target_row["edition_hash"])
                cursor = conn.execute(
                    """
                    UPDATE rollout_state
                    SET active_edition_id = ?,
                        active_edition_hash = ?,
                        canary_edition_id = ?,
                        canary_ratio = ?,
                        lock_version = ?,
                        updated_by = ?,
                        updated_at = ?,
                        reason = ?
                    WHERE state_key = 'active' AND lock_version = ?
                    """,
                    (
                        target_edition_id,
                        target_hash,
                        canary_edition_id,
                        float(canary_ratio),
                        new_version,
                        operator,
                        now,
                        reason,
                        expected_version,
                    ),
                )
                if cursor.rowcount != 1:
                    raise OptimisticLockConflictError(
                        expected_version=expected_version,
                        actual_version=actual_version,
                        current_edition_id=from_edition_id,
                    )
                conn.execute(
                    """
                    INSERT INTO rollout_history (
                        from_edition_id, to_edition_id, to_edition_hash,
                        lock_version, operator, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        from_edition_id,
                        target_edition_id,
                        target_hash,
                        new_version,
                        operator,
                        reason,
                        now,
                    ),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
        return self.get_active_state()

    def list_rollout_history(self, limit: int = 50) -> list[dict[str, Any]]:
        """Retrieve recent rollout edition transitions."""
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT id, from_edition_id, to_edition_id, to_edition_hash,
                       lock_version, operator, reason, created_at
                FROM rollout_history
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(r) for r in rows]

    def insert_replay_record(self, record: dict[str, Any]) -> None:
        """Persist a single rewrite audit record into the WAL replay ledger."""
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT OR REPLACE INTO replay_ledger (
                    record_id, query_id, raw_query, edition_id, edition_hash,
                    lock_version, rewrite_expression, accepted_grades_json,
                    intercepted_tickets_json, beam_score, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(record["record_id"]),
                    str(record["query_id"]),
                    str(record["raw_query"]),
                    str(record["edition_id"]),
                    str(record["edition_hash"]),
                    int(record["lock_version"]),
                    str(record["rewrite_expression"]),
                    json.dumps(record["accepted_grades"], ensure_ascii=False, allow_nan=False),
                    json.dumps(record["intercepted_tickets"], ensure_ascii=False, allow_nan=False),
                    float(record["beam_score"]),
                    str(record.get("created_at") or utc_now_iso()),
                ),
            )
            conn.execute("COMMIT;")

    def list_replay_records(
        self,
        edition_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query persisted rewrite audit records, optionally filtered by edition."""
        with self.connection() as conn:
            if edition_id is not None:
                rows = conn.execute(
                    """
                    SELECT record_id, query_id, raw_query, edition_id, edition_hash,
                           lock_version, rewrite_expression, accepted_grades_json,
                           intercepted_tickets_json, beam_score, created_at
                    FROM replay_ledger
                    WHERE edition_id = ?
                    ORDER BY created_at DESC, record_id ASC
                    LIMIT ?
                    """,
                    (edition_id, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT record_id, query_id, raw_query, edition_id, edition_hash,
                           lock_version, rewrite_expression, accepted_grades_json,
                           intercepted_tickets_json, beam_score, created_at
                    FROM replay_ledger
                    ORDER BY created_at DESC, record_id ASC
                    LIMIT ?
                    """,
                    (max(1, int(limit)),),
                ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            results.append(
                {
                    "record_id": str(row["record_id"]),
                    "query_id": str(row["query_id"]),
                    "raw_query": str(row["raw_query"]),
                    "edition_id": str(row["edition_id"]),
                    "edition_hash": str(row["edition_hash"]),
                    "lock_version": int(row["lock_version"]),
                    "rewrite_expression": str(row["rewrite_expression"]),
                    "accepted_grades": json.loads(row["accepted_grades_json"]),
                    "intercepted_tickets": json.loads(row["intercepted_tickets_json"]),
                    "beam_score": float(row["beam_score"]),
                    "created_at": str(row["created_at"]),
                }
            )
        return results

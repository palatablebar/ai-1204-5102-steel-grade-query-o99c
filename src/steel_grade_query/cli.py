"""Command-line interface for cross-standard steel grade query rewriting and edition rollout."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from steel_grade_query.alloy_lexer.service import AlloyLexerService
from steel_grade_query.beam_rewrite_engine.contracts import BeamConfig
from steel_grade_query.beam_rewrite_engine.service import BeamRewriteEngineService
from steel_grade_query.core.edition_sqlite import (
    EditionSQLiteStore,
    OptimisticLockConflictError,
    default_config_path,
)
from steel_grade_query.grade_replay_ledger.service import GradeReplayLedgerService
from steel_grade_query.rollout_window_mgr.contracts import (
    EvalQuerySample,
    RolloutSwitchRequest,
)
from steel_grade_query.rollout_window_mgr.service import RolloutWindowMgrService
from steel_grade_query.smelt_dict_store.service import SmeltDictStoreService
from steel_grade_query.standard_crosswalk.service import StandardCrosswalkService
from steel_grade_query.yield_floor_guard.service import YieldFloorGuardService


@dataclass
class ServiceBundle:
    """Wired application services sharing a single SQLite WAL store."""

    store: EditionSQLiteStore
    lexer: AlloyLexerService
    dict_store: SmeltDictStoreService
    crosswalk: StandardCrosswalkService
    guard: YieldFloorGuardService
    rewriter: BeamRewriteEngineService
    rollout: RolloutWindowMgrService
    ledger: GradeReplayLedgerService


def build_service_bundle(
    db_path: str | Path,
    config_path: str | Path | None = None,
    initial_edition_id: str | None = None,
) -> ServiceBundle:
    """Initialize SQLite WAL store, seed editions, and wire all seven domain services."""
    store = EditionSQLiteStore(db_path=db_path)
    store.seed_from_config(config_path=config_path, initial_edition_id=initial_edition_id)

    lexer = AlloyLexerService()
    dict_store = SmeltDictStoreService(store=store)
    crosswalk = StandardCrosswalkService(dict_service=dict_store)
    guard = YieldFloorGuardService(dict_service=dict_store)
    rewriter = BeamRewriteEngineService(
        lexer_service=lexer,
        dict_service=dict_store,
        crosswalk_service=crosswalk,
        guard_service=guard,
        default_config=BeamConfig(),
    )
    rollout = RolloutWindowMgrService(store=store, dict_service=dict_store)
    ledger = GradeReplayLedgerService(
        store=store,
        rewrite_service=rewriter,
        rollout_service=rollout,
        dict_service=dict_store,
    )
    return ServiceBundle(
        store=store,
        lexer=lexer,
        dict_store=dict_store,
        crosswalk=crosswalk,
        guard=guard,
        rewriter=rewriter,
        rollout=rollout,
        ledger=ledger,
    )


def _sample_data_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "sample_data"


def _load_sample_json(filename: str) -> dict[str, Any]:
    path = _sample_data_dir() / filename
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def run_demo_workflow(
    db_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Execute normal procurement workflow with edition rollout propagation and replay diff."""
    if db_path is None:
        with tempfile.TemporaryDirectory(prefix="steel_grade_demo_") as tmp_dir:
            return _execute_demo(Path(tmp_dir) / "demo.db", config_path)
    return _execute_demo(Path(db_path), config_path)


def _execute_demo(db_path: Path, config_path: str | Path | None) -> dict[str, Any]:
    bundle = build_service_bundle(
        db_path=db_path,
        config_path=config_path,
        initial_edition_id="GB1591-2008",
    )
    initial_state = bundle.rollout.get_rollout_state()
    pre_switch_result, pre_entry = bundle.ledger.rewrite_and_record(
        raw_query="建筑钢结构 Q355B δ=14mm",
        query_id="DEMO-PRE",
    )

    # Propagate active edition from GB1591-2008 -> GB1591-2018 via CAS optimistic lock.
    switched_state = bundle.rollout.switch_edition(
        RolloutSwitchRequest(
            target_edition_id="GB1591-2018",
            expected_version=initial_state.lock_version,
            operator="demo-release",
            reason="upgrade structural yield floor from 345 MPa to 355 MPa",
        )
    )

    normal_data = _load_sample_json("procurement_queries_normal.json")
    rewrites: list[dict[str, Any]] = []
    eval_samples: list[EvalQuerySample] = []

    for item in normal_data.get("queries", []):
        res, entry = bundle.ledger.rewrite_and_record(
            raw_query=str(item["raw_query"]),
            query_id=str(item["query_id"]),
        )
        rewrites.append(
            {
                "query_id": res.query_id,
                "record_id": entry.record_id,
                "edition_id": res.edition_id,
                "canonical_grade": res.canonical_grade,
                "best_expression": res.best_expression,
                "accepted_grades": list(res.accepted_grades),
                "intercepted_count": len(res.intercepted_tickets),
                "intercepted_tickets": [t.to_dict() for t in res.intercepted_tickets],
            }
        )
        forbidden = set(item.get("forbidden_downgrades", []))
        leaks = sum(1 for g in res.accepted_grades if g in forbidden)
        eval_samples.append(
            EvalQuerySample(
                query_id=res.query_id,
                raw_query=res.raw_query,
                predicted_grades=res.accepted_grades,
                relevant_grades=tuple(item.get("expected_equivalents", [])),
                intercepted_count=len(res.intercepted_tickets),
                downgrade_leaks=leaks,
            )
        )

    eval_report = bundle.rollout.evaluate_samples(
        edition_id=switched_state.active_edition_id,
        samples=eval_samples,
    )
    replay_diff = bundle.ledger.compare_editions(
        raw_query="建筑钢结构 Q355B δ=14mm",
        baseline_edition_id="GB1591-2008",
        candidate_edition_id="GB1591-2018",
        query_id="DEMO-DIFF",
    )

    return {
        "mode": "demo",
        "journal_mode": bundle.store.journal_mode(),
        "initial_edition": initial_state.active_edition_id,
        "active_state": switched_state.to_dict(),
        "cache_telemetry": bundle.dict_store.cache_telemetry().to_dict(),
        "pre_switch_sample": {
            "record_id": pre_entry.record_id,
            "edition_id": pre_switch_result.edition_id,
            "best_expression": pre_switch_result.best_expression,
            "intercepted_grades": [t.candidate_grade for t in pre_switch_result.intercepted_tickets],
        },
        "rewrites": rewrites,
        "eval_report": eval_report.to_dict(),
        "edition_replay_diff": replay_diff.to_dict(),
        "ledger_count": len(bundle.ledger.list_entries()),
    }


def run_degraded_workflow(
    db_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Execute degraded, empty, adversarial, and cross-family queries safely."""
    if db_path is None:
        with tempfile.TemporaryDirectory(prefix="steel_grade_degraded_") as tmp_dir:
            return _execute_degraded(Path(tmp_dir) / "degraded.db", config_path)
    return _execute_degraded(Path(db_path), config_path)


def _execute_degraded(db_path: Path, config_path: str | Path | None) -> dict[str, Any]:
    bundle = build_service_bundle(db_path=db_path, config_path=config_path)
    degraded_data = _load_sample_json("procurement_queries_degraded.json")
    outcomes: list[dict[str, Any]] = []
    eval_samples: list[EvalQuerySample] = []

    for item in degraded_data.get("queries", []):
        raw_q = str(item["raw_query"])
        lex_res = bundle.lexer.analyze(raw_q)
        res, entry = bundle.ledger.rewrite_and_record(
            raw_query=raw_q,
            query_id=str(item["query_id"]),
        )
        outcomes.append(
            {
                "query_id": res.query_id,
                "scenario": item.get("scenario", ""),
                "record_id": entry.record_id,
                "has_fullwidth": lex_res.has_fullwidth,
                "has_zero_width": lex_res.has_zero_width,
                "best_expression": res.best_expression,
                "accepted_grades": list(res.accepted_grades),
                "intercepted_tickets": [t.to_dict() for t in res.intercepted_tickets],
                "warnings": list(res.warnings),
            }
        )
        eval_samples.append(
            EvalQuerySample(
                query_id=res.query_id,
                raw_query=raw_q,
                predicted_grades=res.accepted_grades,
                relevant_grades=(),
                intercepted_count=len(res.intercepted_tickets),
                downgrade_leaks=0,
            )
        )

    degraded_eval = bundle.rollout.evaluate_samples(
        edition_id=bundle.rollout.get_rollout_state().active_edition_id,
        samples=eval_samples,
    )
    empty_eval = bundle.rollout.evaluate_samples(
        edition_id=bundle.rollout.get_rollout_state().active_edition_id,
        samples=[],
    )
    return {
        "mode": "degraded",
        "active_state": bundle.rollout.get_rollout_state().to_dict(),
        "outcomes": outcomes,
        "degraded_eval_report": degraded_eval.to_dict(),
        "empty_batch_eval_report": empty_eval.to_dict(),
    }


def _emit_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="steel-grade-query",
        description="Cross-standard steel grade query rewriting and smelting dictionary CLI",
    )
    parser.add_argument("--db", default=None, help="Path to SQLite WAL database file")
    parser.add_argument(
        "--config",
        default=str(default_config_path()),
        help="Path to metallurgy rules JSON configuration",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("demo", help="Run full normal procurement workflow and edition switch demo")
    subparsers.add_parser("degraded", help="Run degraded, empty, and adversarial query workflow")

    rewrite_cmd = subparsers.add_parser("rewrite", help="Rewrite a single steel procurement query")
    rewrite_cmd.add_argument("--query", required=True, help="Raw steel procurement query string")
    rewrite_cmd.add_argument("--query-id", default=None, help="Optional query identifier")
    rewrite_cmd.add_argument("--edition", default=None, help="Optional explicit edition ID")

    switch_cmd = subparsers.add_parser("switch-edition", help="Switch active edition using CAS lock")
    switch_cmd.add_argument("--target", required=True, help="Target edition ID")
    switch_cmd.add_argument("--expected-version", required=True, type=int, help="Expected lock_version")
    switch_cmd.add_argument("--operator", default="cli-operator", help="Operator identifier")
    switch_cmd.add_argument("--reason", default="cli switch", help="Audit reason")

    diff_cmd = subparsers.add_parser("replay-diff", help="Compare query rewrite across two editions")
    diff_cmd.add_argument("--query", required=True, help="Raw steel procurement query string")
    diff_cmd.add_argument("--baseline", required=True, help="Baseline edition ID")
    diff_cmd.add_argument("--candidate", required=True, help="Candidate edition ID")

    export_cmd = subparsers.add_parser("export-ledger", help="Atomically export audit ledger JSON")
    export_cmd.add_argument("--output", required=True, help="Output JSON file path")
    export_cmd.add_argument("--edition", default=None, help="Optional edition ID filter")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        _emit_json(run_demo_workflow(db_path=args.db, config_path=args.config))
        return 0

    if args.command == "degraded":
        _emit_json(run_degraded_workflow(db_path=args.db, config_path=args.config))
        return 0

    if args.db is None:
        with tempfile.TemporaryDirectory(prefix="steel_grade_cli_") as tmp_dir:
            return _dispatch_stateful_command(args, Path(tmp_dir) / "cli.db")
    return _dispatch_stateful_command(args, Path(args.db))


def _dispatch_stateful_command(args: argparse.Namespace, db_path: Path) -> int:
    bundle = build_service_bundle(db_path=db_path, config_path=args.config)

    if args.command == "rewrite":
        result, entry = bundle.ledger.rewrite_and_record(
            raw_query=args.query,
            query_id=args.query_id,
            edition_id=args.edition,
        )
        _emit_json({"rewrite": result.to_dict(), "audit_record": entry.to_dict()})
        return 0

    if args.command == "switch-edition":
        try:
            state = bundle.rollout.switch_edition(
                RolloutSwitchRequest(
                    target_edition_id=args.target,
                    expected_version=args.expected_version,
                    operator=args.operator,
                    reason=args.reason,
                )
            )
            _emit_json(
                {
                    "status": "switched",
                    "active_state": state.to_dict(),
                    "cache_telemetry": bundle.dict_store.cache_telemetry().to_dict(),
                }
            )
            return 0
        except OptimisticLockConflictError as exc:
            _emit_json(
                {
                    "status": "conflict",
                    "error": str(exc),
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                    "current_edition_id": exc.current_edition_id,
                }
            )
            return 2

    if args.command == "replay-diff":
        diff = bundle.ledger.compare_editions(
            raw_query=args.query,
            baseline_edition_id=args.baseline,
            candidate_edition_id=args.candidate,
        )
        _emit_json(diff.to_dict())
        return 0

    if args.command == "export-ledger":
        receipt = bundle.ledger.export_snapshot(
            output_path=args.output,
            edition_id=args.edition,
        )
        _emit_json(receipt.to_dict())
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())

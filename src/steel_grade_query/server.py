"""Standard-library ThreadingHTTPServer exposing metallurgical query rewrite APIs."""

from __future__ import annotations

import argparse
import json
import os
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from steel_grade_query.cli import ServiceBundle, build_service_bundle
from steel_grade_query.core.edition_sqlite import (
    OptimisticLockConflictError,
    default_config_path,
)
from steel_grade_query.rollout_window_mgr.contracts import (
    EvalQuerySample,
    RolloutSwitchRequest,
)
from steel_grade_query.yield_floor_guard.contracts import SubstitutionCheckRequest

ROUTE_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Service health, SQLite WAL status, and active edition"},
    {"method": "GET", "path": "/routes", "summary": "List available JSON API endpoints"},
    {"method": "GET", "path": "/api/v1/editions", "summary": "List smelting dictionary editions and rollout state"},
    {"method": "GET", "path": "/api/v1/crosswalk", "summary": "Inspect equivalence class for ?grade=<code>"},
    {"method": "GET", "path": "/api/v1/ledger", "summary": "Read persisted rewrite audit ledger records"},
    {"method": "POST", "path": "/api/v1/lexer/analyze", "summary": "Lex raw query with character-level offsets"},
    {"method": "POST", "path": "/api/v1/guard/check", "summary": "Arbitrate candidate substitution yield floor"},
    {"method": "POST", "path": "/api/v1/rewrite", "summary": "Rewrite query via beam search and persist audit"},
    {"method": "POST", "path": "/api/v1/rollout/switch", "summary": "Switch active edition using CAS lock_version"},
    {"method": "POST", "path": "/api/v1/rollout/evaluate", "summary": "Compute safe ranking/intercept eval metrics"},
    {"method": "POST", "path": "/api/v1/replay/diff", "summary": "Compare query rewrite deterministically across editions"},
)


class SteelQueryHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying the wired ServiceBundle."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        bundle: ServiceBundle,
    ) -> None:
        self.bundle = bundle
        super().__init__(server_address, SteelQueryRequestHandler)


class SteelQueryRequestHandler(BaseHTTPRequestHandler):
    """JSON HTTP handler routing requests to the seven domain service facades."""

    server: SteelQueryHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy stderr access logs during automated verification and CLI runs.
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length", "0")
        try:
            length = int(length_header)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header") from exc
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        decoded = json.loads(raw.decode("utf-8"))
        if not isinstance(decoded, dict):
            raise ValueError("JSON request body must be an object")
        return decoded

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)
        bundle = self.server.bundle

        try:
            if path == "/healthz":
                state = bundle.rollout.get_rollout_state()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "journal_mode": bundle.store.journal_mode(),
                        "active_edition_id": state.active_edition_id,
                        "lock_version": state.lock_version,
                    },
                )
                return

            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_CATALOG)})
                return

            if path == "/api/v1/editions":
                state = bundle.rollout.get_rollout_state()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "active_state": state.to_dict(),
                        "editions": bundle.dict_store.list_editions(),
                        "cache_telemetry": bundle.dict_store.cache_telemetry().to_dict(),
                        "grade_lexicon": bundle.rewriter.lexicon_for_edition().to_summary_dict(),
                    },
                )
                return

            if path == "/api/v1/crosswalk":
                edition_id = params.get("edition", [None])[0]
                grade = params.get("grade", [None])[0]
                if grade:
                    snap, index, candidates = bundle.crosswalk.expand_equivalents(
                        grade_code=grade,
                        edition_id=edition_id,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "edition_id": snap.edition_id,
                            "edition_hash": snap.edition_hash,
                            "query_grade": grade,
                            "canonical_representative": index.canonical_of(grade),
                            "candidates": [c.to_dict() for c in candidates],
                        },
                    )
                else:
                    snap, index = bundle.crosswalk.get_index(edition_id=edition_id)
                    self._send_json(HTTPStatus.OK, index.to_dict())
                return

            if path == "/api/v1/ledger":
                edition_id = params.get("edition", [None])[0]
                limit = int(params.get("limit", ["100"])[0])
                entries = bundle.ledger.list_entries(edition_id=edition_id, limit=limit)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "count": len(entries),
                        "records": [e.to_dict() for e in entries],
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})
        except (KeyError, ValueError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        bundle = self.server.bundle

        try:
            body = self._read_json_body()

            if path == "/api/v1/lexer/analyze":
                raw_query = str(body.get("query", ""))
                edition_id = body.get("edition_id")
                lex_result = bundle.rewriter.analyze_query(
                    raw_query,
                    edition_id=str(edition_id) if edition_id is not None else None,
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "lexer": lex_result.to_dict(),
                        "highlights": bundle.lexer.extract_highlight_spans(lex_result),
                    },
                )
                return

            if path == "/api/v1/guard/check":
                req = SubstitutionCheckRequest(
                    source_grade=str(body["source_grade"]),
                    candidate_grade=str(body["candidate_grade"]),
                    thickness_mm=float(body["thickness_mm"]) if body.get("thickness_mm") is not None else None,
                    required_impact_temp_c=(
                        float(body["required_impact_temp_c"])
                        if body.get("required_impact_temp_c") is not None
                        else None
                    ),
                    required_impact_joules=(
                        float(body["required_impact_joules"])
                        if body.get("required_impact_joules") is not None
                        else None
                    ),
                    soft_similarity=float(body.get("soft_similarity", 0.0)),
                    edition_id=body.get("edition_id"),
                )
                decision = bundle.guard.check_substitution(req)
                self._send_json(HTTPStatus.OK, decision.to_dict())
                return

            if path == "/api/v1/rewrite":
                raw_query = str(body.get("query", ""))
                query_id = body.get("query_id")
                edition_id = body.get("edition_id")
                result, entry = bundle.ledger.rewrite_and_record(
                    raw_query=raw_query,
                    query_id=str(query_id) if query_id is not None else None,
                    edition_id=str(edition_id) if edition_id is not None else None,
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "rewrite": result.to_dict(),
                        "audit_record": entry.to_dict(),
                    },
                )
                return

            if path == "/api/v1/rollout/switch":
                req = RolloutSwitchRequest(
                    target_edition_id=str(body["target_edition_id"]),
                    expected_version=int(body["expected_version"]),
                    operator=str(body.get("operator", "api-operator")),
                    reason=str(body.get("reason", "api rollout switch")),
                    canary_edition_id=body.get("canary_edition_id"),
                    canary_ratio=float(body.get("canary_ratio", 0.0)),
                )
                state = bundle.rollout.switch_edition(req)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "active_state": state.to_dict(),
                        "cache_telemetry": bundle.dict_store.cache_telemetry().to_dict(),
                    },
                )
                return

            if path == "/api/v1/rollout/evaluate":
                edition_id = str(body.get("edition_id") or bundle.rollout.get_rollout_state().active_edition_id)
                raw_samples = body.get("samples", [])
                samples = [
                    EvalQuerySample(
                        query_id=str(item.get("query_id", f"S-{idx}")),
                        raw_query=str(item.get("raw_query", "")),
                        predicted_grades=tuple(str(g) for g in item.get("predicted_grades", [])),
                        relevant_grades=tuple(str(g) for g in item.get("relevant_grades", [])),
                        intercepted_count=int(item.get("intercepted_count", 0)),
                        downgrade_leaks=int(item.get("downgrade_leaks", 0)),
                    )
                    for idx, item in enumerate(raw_samples)
                ]
                report = bundle.rollout.evaluate_samples(
                    edition_id=edition_id,
                    samples=samples,
                    k=int(body.get("k", 4)),
                )
                self._send_json(HTTPStatus.OK, report.to_dict())
                return

            if path == "/api/v1/replay/diff":
                diff = bundle.ledger.compare_editions(
                    raw_query=str(body["query"]),
                    baseline_edition_id=str(body["baseline_edition_id"]),
                    candidate_edition_id=str(body["candidate_edition_id"]),
                    query_id=body.get("query_id"),
                )
                self._send_json(HTTPStatus.OK, diff.to_dict())
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})
        except OptimisticLockConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": str(exc),
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                    "current_edition_id": exc.current_edition_id,
                },
            )
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | Path = "/tmp/steel_grade_query.db",
    config_path: str | Path | None = None,
    initial_edition_id: str | None = None,
) -> SteelQueryHTTPServer:
    """Create a configured ThreadingHTTPServer bound to (host, port)."""
    bundle = build_service_bundle(
        db_path=db_path,
        config_path=config_path,
        initial_edition_id=initial_edition_id,
    )
    return SteelQueryHTTPServer((host, int(port)), bundle)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Steel grade query rewriting HTTP API server")
    parser.add_argument("--host", default=os.environ.get("STEEL_QUERY_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("STEEL_QUERY_PORT", "8000")))
    parser.add_argument(
        "--db",
        default=os.environ.get("STEEL_QUERY_DB_PATH", "/tmp/steel_grade_query.db"),
    )
    parser.add_argument(
        "--config",
        default=os.environ.get("STEEL_QUERY_CONFIG_PATH", str(default_config_path())),
    )
    args = parser.parse_args(argv)

    server = create_http_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        config_path=args.config,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

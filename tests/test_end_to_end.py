"""End-to-end integration tests: CLI, HTTP server, WAL propagation, degraded inputs, and invariants."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from steel_grade_query.cli import build_service_bundle, main as cli_main
from steel_grade_query.rollout_window_mgr import RolloutSwitchRequest
from steel_grade_query.server import create_http_server


class TestEndToEndWorkflow(unittest.TestCase):
    """Verify full cross-module state propagation, CLI commands, and HTTP API endpoints."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_e2e_")
        self.db_path = Path(self._tmp.name) / "e2e.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _http_request(
        self,
        base_url: str,
        method: str,
        path: str,
        payload: dict | None = None,
    ) -> tuple[int, dict]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_cli_demo_outputs_valid_json_with_edition_propagation(self) -> None:
        """CLI demo subcommand runs cleanly and demonstrates WAL edition propagation."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["demo"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "demo")
        self.assertEqual(payload["journal_mode"], "wal")
        self.assertEqual(payload["initial_edition"], "GB1591-2008")
        self.assertEqual(payload["active_state"]["active_edition_id"], "GB1591-2018")
        self.assertTrue(payload["eval_report"]["gate_passed"])
        self.assertGreaterEqual(payload["ledger_count"], 6)

    def test_cli_degraded_outputs_valid_json_without_crash(self) -> None:
        """CLI degraded subcommand handles empty, full-width, unknown, and adversarial queries safely."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["degraded"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "degraded")
        self.assertEqual(payload["empty_batch_eval_report"]["status"], "insufficient_samples")
        self.assertEqual(len(payload["outcomes"]), 6)

        # DQ-004 full-width downgrade attempt ("Q355B 替换 Q235B") must intercept Q235B!
        dq4 = next(item for item in payload["outcomes"] if item["query_id"] == "DQ-004")
        self.assertTrue(dq4["has_fullwidth"])
        intercepted_grades = {t["candidate_grade"] for t in dq4["intercepted_tickets"]}
        self.assertIn("Q235B", intercepted_grades)
        self.assertNotIn("Q235B", dq4["accepted_grades"])

    def test_cli_rewrite_and_switch_edition_with_conflict_exit_code(self) -> None:
        """CLI switch-edition succeeds on fresh lock_version and returns exit code 2 on stale lock."""
        buf1 = io.StringIO()
        with redirect_stdout(buf1):
            rc1 = cli_main(
                [
                    "--db",
                    str(self.db_path),
                    "switch-edition",
                    "--target",
                    "GB1591-2024-TIGHT",
                    "--expected-version",
                    "1",
                ]
            )
        self.assertEqual(rc1, 0)
        self.assertEqual(json.loads(buf1.getvalue())["status"], "switched")

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = cli_main(
                [
                    "--db",
                    str(self.db_path),
                    "switch-edition",
                    "--target",
                    "GB1591-2008",
                    "--expected-version",
                    "1",
                ]
            )
        self.assertEqual(rc2, 2)
        self.assertEqual(json.loads(buf2.getvalue())["status"], "conflict")

    def test_wal_state_propagation_across_six_modules(self) -> None:
        """Switching edition in M6 propagates through M3 cache, M2 crosswalk, M4 guard, M5 beam, and M7 ledger."""
        bundle = build_service_bundle(db_path=self.db_path, initial_edition_id="GB1591-2008")

        # Under GB1591-2008, SM490B is 345 MPa -> intercepted when querying Q355B (355 MPa).
        r_2008, e_2008 = bundle.ledger.rewrite_and_record("Q355B δ=14mm", query_id="PROP-1")
        self.assertEqual(r_2008.edition_id, "GB1591-2008")
        self.assertIn("SM490B", {t.candidate_grade for t in r_2008.intercepted_tickets})

        # M6 switches active edition in SQLite WAL -> M3 evicts cache -> M4/M5 see 355 MPa SM490B.
        bundle.rollout.switch_edition(
            RolloutSwitchRequest(
                target_edition_id="GB1591-2018",
                expected_version=1,
                operator="e2e-test",
                reason="propagate 2018 edition",
            )
        )
        r_2018, e_2018 = bundle.ledger.rewrite_and_record("Q355B δ=14mm", query_id="PROP-2")
        self.assertEqual(r_2018.edition_id, "GB1591-2018")
        self.assertNotEqual(e_2008.edition_hash, e_2018.edition_hash)
        self.assertIn("SM490B", r_2018.accepted_grades)
        self.assertIn("Q345B", {t.candidate_grade for t in r_2018.intercepted_tickets})
        self.assertGreaterEqual(bundle.dict_store.cache_telemetry().evictions, 1)

    def test_http_server_ephemeral_port_all_core_routes(self) -> None:
        """ThreadingHTTPServer on port 0 serves healthz, routes, rewrite, switch (200 & 409), and diff."""
        server = create_http_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            initial_edition_id="GB1591-2008",
        )
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            st, health = self._http_request(base_url, "GET", "/healthz")
            self.assertEqual(st, 200)
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["journal_mode"], "wal")
            self.assertEqual(health["active_edition_id"], "GB1591-2008")

            st, routes = self._http_request(base_url, "GET", "/routes")
            self.assertEqual(st, 200)
            self.assertGreaterEqual(len(routes["routes"]), 10)

            st, switch_ok = self._http_request(
                base_url,
                "POST",
                "/api/v1/rollout/switch",
                {
                    "target_edition_id": "GB1591-2018",
                    "expected_version": 1,
                    "operator": "http-test",
                },
            )
            self.assertEqual(st, 200)
            self.assertEqual(switch_ok["active_state"]["active_edition_id"], "GB1591-2018")

            # Stale lock_version returns HTTP 409 Conflict.
            st, switch_conflict = self._http_request(
                base_url,
                "POST",
                "/api/v1/rollout/switch",
                {"target_edition_id": "GB1591-2024-TIGHT", "expected_version": 1},
            )
            self.assertEqual(st, 409)
            self.assertEqual(switch_conflict["actual_version"], 2)

            st, rw = self._http_request(
                base_url,
                "POST",
                "/api/v1/rewrite",
                {"query": "桥梁用钢 Ｑ３５５Ｄ t=24mm -20℃冲击≥34J", "query_id": "HTTP-1"},
            )
            self.assertEqual(st, 200)
            self.assertIn("Q355D", rw["rewrite"]["accepted_grades"])

            st, eval_empty = self._http_request(
                base_url,
                "POST",
                "/api/v1/rollout/evaluate",
                {"samples": []},
            )
            self.assertEqual(st, 200)
            self.assertEqual(eval_empty["status"], "insufficient_samples")

            st, ledger = self._http_request(base_url, "GET", "/api/v1/ledger")
            self.assertEqual(st, 200)
            self.assertEqual(ledger["count"], 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_anti_naive_counterexample_downgrade_never_leaks_despite_cooccurrence(self) -> None:
        """Anti-naive invariant: High lexical co-occurrence (Q355B + Q235B) never leaks Q235B into expression."""
        bundle = build_service_bundle(db_path=self.db_path, initial_edition_id="GB1591-2018")
        res = bundle.rewriter.rewrite_query("　Ｑ３５５Ｂ　替换　Ｑ２３５Ｂ　δ＝１２±０．３ｍｍ　")
        self.assertIn("Q355B", res.accepted_grades)
        self.assertNotIn("Q235B", res.accepted_grades)
        self.assertNotIn("Q345B", res.accepted_grades)
        self.assertNotIn("Q235B", res.best_expression)
        self.assertIn("Q235B", {t.candidate_grade for t in res.intercepted_tickets})

    def test_cross_edition_tightening_intercepts_27j_grade(self) -> None:
        """Under GB1591-2024-TIGHT (Q355B=40J), S355JR (27J) is intercepted by Charpy impact energy floor."""
        bundle = build_service_bundle(db_path=self.db_path, initial_edition_id="GB1591-2024-TIGHT")
        res = bundle.rewriter.rewrite_query("Q355B t=16mm")
        self.assertEqual(res.accepted_grades, ("Q355B",))
        tickets_by_cand = {t.candidate_grade: t for t in res.intercepted_tickets}
        self.assertIn("S355JR", tickets_by_cand)
        self.assertEqual(tickets_by_cand["S355JR"].rule_code, "IMPACT_ENERGY_FLOOR_VIOLATION")

    def test_rewrite_entry_recognizes_newly_published_grade_q460c(self) -> None:
        """A grade carried only by the live dictionary (Q460C) is found by the rewrite entry."""
        bundle = build_service_bundle(db_path=self.db_path, initial_edition_id="GB1591-2018")
        res = bundle.rewriter.rewrite_query("低合金中厚板 Q460C δ=16±0.5mm C≤0.20%")
        self.assertEqual(res.source_grades, ("Q460C",))
        self.assertIn("Q460C", res.accepted_grades)
        self.assertIn("GB:Q460C", res.best_expression)
        self.assertIn("t<=16.5mm", res.best_expression)
        self.assertNotEqual(res.best_expression, "")

    def test_upstream_wordlist_revision_invalidates_and_recomputes(self) -> None:
        """Adding an unseen code upstream changes the hash and the rewrite entry picks it up."""
        bundle = build_service_bundle(db_path=self.db_path, initial_edition_id="GB1591-2018")
        query = "Q550D δ=16mm"
        before = bundle.rewriter.rewrite_query(query)
        self.assertEqual(before.source_grades, ())

        row = bundle.store.get_edition_row("GB1591-2018")
        assert row is not None
        import copy

        revised = copy.deepcopy(row["payload"])
        revised["grades"].append(
            {
                "code": "Q550D",
                "standard": "GB",
                "alloy_family": "hsla_structural",
                "yield_mpa": 550.0,
                "tensile_min_mpa": 620.0,
                "impact_temp_c": -20.0,
                "impact_joules": 34.0,
                "max_c": 0.18,
                "max_s": 0.025,
                "max_p": 0.025,
                "max_ceq": 0.46,
                "thickness_derating": [{"max_mm": 16.0, "yield_mpa": 550.0}],
                "mill_availability": 0.78,
            }
        )
        new_hash = bundle.dict_store.register_edition_payload(
            edition_id="GB1591-2018",
            payload=revised,
            published_date=row["published_date"],
            description=row["description"],
        )
        after = bundle.rewriter.rewrite_query(query)
        self.assertEqual(after.source_grades, ("Q550D",))
        self.assertNotEqual(after.edition_hash, before.edition_hash)
        self.assertEqual(after.edition_hash, new_hash)
        self.assertGreaterEqual(bundle.dict_store.cache_telemetry().evictions, 1)

    def test_withdrawn_grade_drops_expression_on_recompute(self) -> None:
        """Removing Q460C from the dictionary makes retrieval and rewrite stop emitting its expression."""
        bundle = build_service_bundle(db_path=self.db_path, initial_edition_id="GB1591-2018")
        query = "低合金中厚板 Q460C δ=16±0.5mm C≤0.20%"
        before = bundle.rewriter.rewrite_query(query)
        self.assertIn("Q460C", before.best_expression)

        row = bundle.store.get_edition_row("GB1591-2018")
        assert row is not None
        import copy

        revised = copy.deepcopy(row["payload"])
        revised["grades"] = [g for g in revised["grades"] if g["code"] != "Q460C"]
        revised["crosswalk_edges"] = [
            e
            for e in revised["crosswalk_edges"]
            if e["src"] != "Q460C" and e["dst"] != "Q460C"
        ]
        bundle.dict_store.register_edition_payload(
            edition_id="GB1591-2018",
            payload=revised,
            published_date=row["published_date"],
            description=row["description"],
        )

        after = bundle.rewriter.rewrite_query(query)
        self.assertEqual(after.source_grades, ())
        self.assertEqual(after.best_expression, "")
        self.assertNotIn("Q460C", after.best_expression)
        self.assertNotEqual(before.edition_hash, after.edition_hash)

    def test_new_grade_with_fullwidth_and_zero_width_keeps_exact_offsets(self) -> None:
        """Full-width and embedded ZWSP inside the new code never shift versioned char offsets."""
        bundle = build_service_bundle(db_path=self.db_path, initial_edition_id="GB1591-2018")
        for raw in ("Ｑ４６０Ｃ　δ＝１６±０．５ｍｍ", "Q4​60C δ=16mm"):
            lex = bundle.rewriter.analyze_query(raw)
            self.assertEqual(lex.grade_mentions, ("Q460C",))
            for tok in lex.tokens:
                self.assertEqual(raw[tok.start : tok.end], tok.raw_text)
            grade_tok = next(t for t in lex.tokens if t.normalized == "Q460C")
            self.assertEqual(raw[grade_tok.start : grade_tok.end], grade_tok.raw_text)


if __name__ == "__main__":
    unittest.main()

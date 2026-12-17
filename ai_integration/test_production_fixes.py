"""
Regression & verification suite for SamarthX production fixes:
1. Production CSP allows `wss:` in `connect-src`.
2. Database connection/SQL errors raise `DatabaseQueryError` (never silent `0`).
3. `run_query_pipeline` returns full verified metrics/guardrails/stats/intent_meta.
4. Flask `/api/ai-chat` HTTP fallback matches the WebSocket pipeline schema.
5. `service_manager` respects `AI_SERVICES_MANAGED_EXTERNALLY` and Linux lookup logic.
6. Frontend widget templates are byte-for-byte synced with `wss://<host>/ws` & HTTP KPI sync.
7. `requirement.txt` and `deploy/` Nginx + systemd configs are complete.
8. Live WebSocket server serves both `/` and `/ws` handshake, `ping`/`pong`, and `chat_query`.
"""

import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(PROJECT_ROOT / "ai_integration") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "ai_integration"))


class ProductionFixesTestSuite(unittest.TestCase):
    def test_1_production_csp_allows_wss(self):
        env = os.environ.copy()
        env["SUPERSET_ENV"] = "production"
        env["SUPERSET_SECRET_KEY"] = "test-production-secret-key"
        env["GUEST_TOKEN_JWT_SECRET"] = "test-production-jwt-secret"
        code = (
            "import json, superset_config; "
            "csp = superset_config.TALISMAN_CONFIG['content_security_policy']['connect-src']; "
            "print(json.dumps({'prod': superset_config.IS_PRODUCTION, 'connect_src': csp}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(data["prod"])
        self.assertIn("wss:", data["connect_src"])

    def test_2_database_errors_propagate_never_zero(self):
        import psycopg2
        from ai_integration.env_loader import DatabaseQueryError
        from ai_integration import chart_engine, dynamic_router, query_pipeline

        with patch.object(
            psycopg2,
            "connect",
            side_effect=psycopg2.OperationalError("simulated connection refused to 172.16.0.119"),
        ):
            with self.assertRaises(DatabaseQueryError):
                chart_engine.execute_dynamic_query(
                    "SELECT COUNT(*) FROM employee_profiles WHERE deleted_at IS NULL",
                    db="employee_db",
                    raise_on_error=True,
                )

            with self.assertRaises(DatabaseQueryError):
                dynamic_router.resolve_query("how many female teachers are there?")

            from ai_integration.guardrails import GuardrailResult

            safe = GuardrailResult(True, "test", "safe", None, "stub", "model")
            with patch.object(query_pipeline.guardrail, "evaluate", return_value=safe):
                res = query_pipeline.run_query_pipeline(
                    raw_question="how many female teachers are there?",
                    stats_state=query_pipeline.default_stats_state(),
                    ensure_n8n_fn=lambda *a, **kw: False,
                    n8n_max_attempts=1,
                )
            payload = res["payload"]
            self.assertTrue(payload.get("db_error"), f"Expected db_error=True, got {payload}")
            self.assertIn("unable to reach", payload["answer"].lower())
            self.assertNotIn(" 0 ", f" {payload['answer']} ")

    def test_3_shared_pipeline_verified_chart_payload(self):
        from ai_integration import query_pipeline

        fake_aligned = {
            "category": "Social Category",
            "target_kpi": "social_st",
            "title": "Social Category Distribution",
            "filter_tag": "ST",
            "value": "1,803",
            "numeric_value": 1803,
            "matched_slices": {"ST": 1803},
            "auth_text": "1,803 employees registered under ST category",
            "sql": "SELECT COUNT(*) FROM employee_profiles WHERE social_category = 'ST' AND deleted_at IS NULL",
            "db": "PostgreSQL (employee_db)",
        }
        steps_seen = []
        from ai_integration.guardrails import GuardrailResult

        safe = GuardrailResult(True, "test", "safe", None, "stub", "model")
        with patch.object(query_pipeline, "resolve_query", return_value=fake_aligned), \
                patch.object(query_pipeline.guardrail, "evaluate", return_value=safe):
            res = query_pipeline.run_query_pipeline(
                raw_question="how many st employees are there?",
                stats_state=query_pipeline.default_stats_state(),
                on_step=steps_seen.append,
            )

        self.assertEqual(res["status_code"], 200)
        self.assertTrue(res["should_broadcast"])
        payload = res["payload"]
        self.assertIn("1,803", payload["answer"])
        self.assertEqual(payload["sql"], fake_aligned["sql"])
        self.assertEqual(payload["guardrail"]["status"], "SAFE")
        self.assertEqual(payload["extracted_metric"]["numeric_value"], 1803)
        self.assertEqual(payload["stats"]["last_query_metric"]["numeric_value"], 1803)
        self.assertEqual(payload["intent_meta"]["target_category"], "Social Category")
        self.assertGreaterEqual(len(steps_seen), 2)

    def test_4_flask_http_fallback_route_parity(self):
        from flask import Flask
        from ai_integration import query_pipeline
        import superset_config

        app = Flask("test_samarthx_http_fallback")
        with patch.dict(os.environ, {"AI_SERVICES_MANAGED_EXTERNALLY": "true"}):
            superset_config.FLASK_APP_MUTATOR(app)

        fake_pipeline_result = {
            "status_code": 200,
            "should_broadcast": True,
            "payload": {
                "type": "chat_response",
                "question": "how many st employees?",
                "answer": "According to verified records, there are 1,803 ST employees.",
                "sql": "SELECT COUNT(*) FROM employee_profiles",
                "db": "PostgreSQL (employee_db)",
                "guardrail": {"status": "SAFE", "tier": "fast", "latency_ms": 0.4},
                "intent_meta": {"intent_summary": "Social Category", "target_category": "Social Category"},
                "stats": {"last_query_metric": {"title": "Social Category", "value": "1,803", "numeric_value": 1803}},
                "extracted_metric": {"title": "Social Category", "value": "1,803", "numeric_value": 1803},
                "total_latency_ms": 12.0,
            },
        }

        client = app.test_client()
        with patch.object(query_pipeline, "run_query_pipeline", return_value=fake_pipeline_result):
            resp = client.post("/api/ai-chat", json={"question": "how many st employees?"})
            self.assertEqual(resp.status_code, 200)
            body = resp.get_json()
            self.assertEqual(body["answer"], fake_pipeline_result["payload"]["answer"])
            self.assertEqual(body["extracted_metric"]["numeric_value"], 1803)
            self.assertEqual(body["stats"]["last_query_metric"]["numeric_value"], 1803)
            self.assertEqual(body["guardrail"]["status"], "SAFE")

        bad_resp = client.post("/api/ai-chat", json={"question": "   "})
        self.assertEqual(bad_resp.status_code, 400)

    def test_5_service_manager_external_mode(self):
        from ai_integration import service_manager

        with patch.dict(os.environ, {"AI_SERVICES_MANAGED_EXTERNALLY": "true"}), \
             patch.object(service_manager, "is_n8n_http_ready", return_value=False), \
             patch.object(service_manager, "is_websocket_ready", return_value=False), \
             patch.object(service_manager, "start_n8n_process") as mock_start_n8n, \
             patch.object(service_manager, "start_websocket_process") as mock_start_ws:
            self.assertTrue(service_manager.is_managed_externally())
            self.assertFalse(service_manager.ensure_n8n_running(timeout=0.1))
            services = service_manager.ensure_all_services(wait_for_ready=False)
            self.assertEqual(services, {"n8n": False, "websocket": False})
            mock_start_n8n.assert_not_called()
            mock_start_ws.assert_not_called()

    def test_6_widget_wss_and_template_parity(self):
        paths = [
            PROJECT_ROOT / "custom_templates" / "tail_js_custom_extra.html",
            PROJECT_ROOT / "ai_integration" / "chat_widget.html",
        ]
        venv_tpl = PROJECT_ROOT / "venv_310" / "Lib" / "site-packages" / "superset" / "templates" / "tail_js_custom_extra.html"
        if venv_tpl.exists():
            paths.append(venv_tpl)

        hashes = {}
        content = ""
        for p in paths:
            self.assertTrue(p.exists(), f"Missing widget template: {p}")
            raw = p.read_bytes()
            hashes[str(p)] = hashlib.sha256(raw).hexdigest()
            content = raw.decode("utf-8")

        self.assertEqual(len(set(hashes.values())), 1, f"Template hash mismatch: {hashes}")
        self.assertTrue("wss://${window.location.host}/ws" in content, "Missing production wss://<host>/ws URL")
        self.assertTrue("ws://127.0.0.1:${WS_PORT}" in content, "Missing local loopback WS URL")
        self.assertTrue("syncDashboardWithAIOutput(data.extracted_metric, data.stats)" in content, "Missing HTTP extracted_metric sync")
        self.assertTrue("syncDashboardWithAIOutput(data.stats.last_query_metric, data.stats)" in content, "Missing HTTP stats KPI sync")
        self.assertTrue("if (!res.ok && !data.answer)" in content, "Missing HTTP non-2xx guard")
        self.assertTrue("if (data.type === 'error' && !data.answer)" in content, "Missing HTTP error-payload guard")

    def test_7_requirements_and_deploy_artifacts(self):
        req_text = (PROJECT_ROOT / "requirement.txt").read_text(encoding="utf-8").lower()
        self.assertIn("websockets", req_text)

        nginx_conf = (PROJECT_ROOT / "deploy" / "nginx" / "superset.conf").read_text(encoding="utf-8")
        self.assertIn("location /ws", nginx_conf)
        self.assertIn("proxy_pass http://127.0.0.1:5001;", nginx_conf)
        self.assertIn("Upgrade $http_upgrade;", nginx_conf)

        ws_unit = (PROJECT_ROOT / "deploy" / "systemd" / "samarthx-ws.service").read_text(encoding="utf-8")
        n8n_unit = (PROJECT_ROOT / "deploy" / "systemd" / "samarthx-n8n.service").read_text(encoding="utf-8")
        sup_unit = (PROJECT_ROOT / "deploy" / "systemd" / "superset.service").read_text(encoding="utf-8")
        self.assertIn("-m ai_integration.websocket_server", ws_unit)
        self.assertIn("n8n start", n8n_unit)
        self.assertIn("AI_SERVICES_MANAGED_EXTERNALLY=true", sup_unit)

    def test_8_live_websocket_root_and_ws_path(self):
        import websockets
        from ai_integration import websocket_server

        for proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
            os.environ.pop(proxy_var, None)
        os.environ["NO_PROXY"] = "127.0.0.1,localhost"

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        async def _exercise():
            async with await websocket_server.ws_serve(
                websocket_server.handle_client,
                "127.0.0.1",
                port,
            ):
                for path in ("", "/ws"):
                    uri = f"ws://127.0.0.1:{port}{path}"
                    async with websockets.connect(uri, open_timeout=5) as ws:
                        ack = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                        self.assertEqual(ack["type"], "connection_ack")
                        self.assertEqual(ack["status"], "connected")

                        await ws.send(json.dumps({"type": "ping"}))
                        pong = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                        self.assertEqual(pong["type"], "pong")

                        await ws.send(json.dumps({"type": "chat_query", "question": "hello"}))
                        final_msg = None
                        for _ in range(10):
                            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=25))
                            if msg.get("type") == "chat_response":
                                final_msg = msg
                                break
                        self.assertIsNotNone(final_msg, f"Did not receive chat_response on {uri}")
                        self.assertTrue(final_msg.get("out_of_scope"))
                        self.assertTrue(bool(final_msg.get("answer")))

        asyncio.run(_exercise())


if __name__ == "__main__":
    unittest.main(verbosity=2)

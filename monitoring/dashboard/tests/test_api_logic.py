"""Tests for the dashboard API handlers.

The handlers are plain functions, so they are called directly here - no
FastAPI, no uvicorn and no network needed. The HTTP level is covered by
``test_api.py`` where fastapi is installed.

Run with:
    python -m unittest discover -s monitoring/dashboard/tests -v
"""

import os
import subprocess
import sys
import threading
import time
import unittest

from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
DASHBOARD_DIR = TESTS_DIR.parent

for path in (str(DASHBOARD_DIR), str(TESTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import fake_prometheus  # noqa: E402
import server  # noqa: E402


class FakeServer:
    def __init__(self):
        self.httpd = fake_prometheus.build_server("127.0.0.1", 0)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self):
        host, port = self.httpd.server_address[0], self.httpd.server_address[1]
        return "http://%s:%d" % (host, port)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        return False


class HandlerTests(unittest.TestCase):
    """The handlers are pointed at the test double Prometheus."""

    @classmethod
    def setUpClass(cls):
        cls.fake = FakeServer()
        cls.fake.__enter__()
        cls.original_url = server.CONFIG["prometheus"]["url"]
        server.CONFIG["prometheus"]["url"] = cls.fake.url

    @classmethod
    def tearDownClass(cls):
        server.CONFIG["prometheus"]["url"] = cls.original_url
        cls.fake.__exit__(None, None, None)

    def test_config_handler(self):
        payload = server.api_config()
        self.assertEqual(len(payload["strategies"]), 3)
        self.assertAlmostEqual(payload["cost"]["cost_per_pod_hour"], 0.10)
        self.assertEqual(payload["slo"]["latency_ms"], 200)
        self.assertIn("refresh_seconds", payload)

    def test_health_handler(self):
        payload = server.api_health()
        self.assertEqual(payload["dashboard"], "ok")
        self.assertTrue(payload["prometheus"]["available"])

    def test_summary_handler(self):
        payload = server.api_summary(window="30m")
        self.assertTrue(payload["available"])
        self.assertIn("pace-hpa", payload["strategies"])
        self.assertIn("pace-costaware", payload["strategies"])
        totals = payload["totals"]
        self.assertGreater(totals["pods"], 0)
        self.assertIsNotNone(totals["cpu_utilisation_pct"])
        self.assertIsNotNone(totals["memory_utilisation_pct"])
        self.assertIsNotNone(totals["cost_per_hour"])
        self.assertGreater(totals["request_rate"], 0)

    def test_summary_strategy_blocks_are_complete(self):
        payload = server.api_summary(window="30m")
        strategy = payload["strategies"]["pace-hpa"]
        self.assertIsNotNone(strategy["pods"]["current"])
        self.assertIsNotNone(strategy["cpu"]["utilisation_pct"])
        self.assertIsNotNone(strategy["memory"]["utilisation_pct"])
        self.assertIsNotNone(strategy["request_rate"]["peak"])
        self.assertIsNotNone(strategy["latency"]["p95_current_ms"])
        self.assertIsNotNone(strategy["slo"]["pod_hours"])
        self.assertIsNotNone(strategy["cost"]["per_hour"])

    def test_series_handler(self):
        payload = server.api_series(window="30m")
        self.assertTrue(payload["available"])
        for signal in ("pods", "request_rate", "latency_p95", "cpu_cores"):
            self.assertIn(signal, payload["signals"])
            self.assertTrue(payload["signals"][signal])
        points = payload["signals"]["pods"]["pace-hpa"]
        self.assertEqual(len(points[0]), 2)
        self.assertIsInstance(points[0][0], float)

    def test_evaluations_handler_without_exported_runs(self):
        payload = server.api_evaluations()
        self.assertIn("rows", payload)
        self.assertIn("results_dir", payload)

    def test_live_evaluation_handler(self):
        payload = server.api_evaluations_live(window="30m")
        self.assertTrue(payload["available"])
        self.assertTrue(payload["results"])
        row = payload["results"][0]
        self.assertIn("pod_hours", row)
        self.assertIn("slo_violation_seconds", row)
        self.assertIn("estimated_cost", row)


class OfflineBehaviourTests(unittest.TestCase):
    """With no Prometheus the dashboard must say so, not invent numbers."""

    @classmethod
    def setUpClass(cls):
        cls.original_url = server.CONFIG["prometheus"]["url"]
        server.CONFIG["prometheus"]["url"] = "http://127.0.0.1:1"

    @classmethod
    def tearDownClass(cls):
        server.CONFIG["prometheus"]["url"] = cls.original_url

    def test_summary_reports_the_failure(self):
        payload = server.api_summary(window="30m")
        self.assertFalse(payload["available"])
        self.assertTrue(payload["error"])
        self.assertEqual(payload["strategies"], {})
        self.assertEqual(payload["totals"], {})

    def test_series_reports_the_failure(self):
        payload = server.api_series(window="30m")
        self.assertFalse(payload["available"])
        self.assertEqual(payload["signals"], {})

    def test_health_reports_the_failure(self):
        payload = server.api_health()
        self.assertFalse(payload["prometheus"]["available"])


class StaticAssetTests(unittest.TestCase):
    def test_the_page_and_its_assets_exist(self):
        static = DASHBOARD_DIR / "static"
        for relative in ("index.html", "css/dashboard.css", "js/api.js", "js/charts.js", "js/app.js"):
            self.assertTrue((static / relative).is_file(), "%s is missing" % relative)

    def test_the_page_contains_every_section(self):
        html = (DASHBOARD_DIR / "static" / "index.html").read_text(encoding="utf-8")
        for section in ("overview", "traffic", "cluster", "cost", "comparison", "evaluation", "status"):
            self.assertIn('id="view-%s"' % section, html)

    def test_the_scripts_are_loaded_in_order(self):
        html = (DASHBOARD_DIR / "static" / "index.html").read_text(encoding="utf-8")
        self.assertLess(html.index("/static/js/api.js"), html.index("/static/js/charts.js"))
        self.assertLess(html.index("/static/js/charts.js"), html.index("/static/js/app.js"))

    def test_the_scripts_have_no_syntax_error(self):
        node = _find_node()
        if not node:
            self.skipTest("node is not installed, skipping the JavaScript syntax check")
        for script in ("api.js", "charts.js", "app.js"):
            path = DASHBOARD_DIR / "static" / "js" / script
            result = subprocess.run(
                [node, "--check", str(path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            self.assertEqual(
                result.returncode,
                0,
                "%s has a JavaScript syntax error:\n%s" % (script, result.stdout.decode("utf-8", "replace")),
            )


def _find_node():
    for candidate in ("node", "node.exe"):
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            full = os.path.join(directory, candidate)
            if os.path.isfile(full):
                return full
    return None


if __name__ == "__main__":
    unittest.main(verbosity=2)

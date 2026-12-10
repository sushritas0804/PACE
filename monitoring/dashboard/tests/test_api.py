"""End-to-end tests for the dashboard HTTP API.

A real uvicorn process is started with the dashboard application and the test
double Prometheus, and the endpoints are called over HTTP - the same way the
browser calls them.

Skipped when fastapi/uvicorn are not installed (they are listed in
``monitoring/dashboard/requirements.txt``).

Run with:
    python -m unittest discover -s monitoring/dashboard/tests -v
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request

from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
DASHBOARD_DIR = TESTS_DIR.parent

for path in (str(DASHBOARD_DIR), str(TESTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

try:
    import fastapi  # noqa: F401
    import uvicorn  # noqa: F401

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

import fake_prometheus  # noqa: E402


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def get_json(url: str, timeout: float = 10.0):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def get_text(url: str, timeout: float = 10.0):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.status, response.read().decode("utf-8")


@unittest.skipUnless(HAS_FASTAPI, "fastapi/uvicorn are not installed")
class DashboardApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prom_server = fake_prometheus.build_server("127.0.0.1", 0)
        cls.prom_thread = threading.Thread(target=cls.prom_server.serve_forever, daemon=True)
        cls.prom_thread.start()
        prom_host, prom_port = cls.prom_server.server_address[0], cls.prom_server.server_address[1]

        cls.port = free_port()
        env = dict(os.environ)
        env["PACE_PROMETHEUS_URL"] = "http://%s:%d" % (prom_host, prom_port)
        env["PYTHONPATH"] = str(DASHBOARD_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        cls.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(cls.port)],
            cwd=str(DASHBOARD_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        cls.base = "http://127.0.0.1:%d" % cls.port
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                get_json(cls.base + "/api/health", timeout=2)
                return
            except (urllib.error.URLError, OSError):
                if cls.process.poll() is not None:
                    output = cls.process.stdout.read().decode("utf-8", "replace")
                    raise AssertionError("the dashboard server died:\n%s" % output)
                time.sleep(0.4)
        raise AssertionError("the dashboard server did not start in time")

    @classmethod
    def tearDownClass(cls):
        if cls.process.poll() is None:
            cls.process.terminate()
            try:
                cls.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                cls.process.kill()
        cls.prom_server.shutdown()
        cls.prom_server.server_close()
        cls.prom_thread.join(timeout=5)

    def test_index_page_is_served(self):
        status, body = get_text(self.base + "/")
        self.assertEqual(status, 200)
        self.assertIn("PACE", body)
        self.assertIn("Traffic Monitoring", body)
        self.assertIn("Evaluation Results", body)

    def test_static_assets_are_served(self):
        status, body = get_text(self.base + "/static/css/dashboard.css")
        self.assertEqual(status, 200)
        self.assertIn(".sidebar", body)
        status, body = get_text(self.base + "/static/js/app.js")
        self.assertEqual(status, 200)
        self.assertIn("renderOverview", body)

    def test_config_exposes_the_strategies_and_the_cost_model(self):
        status, payload = get_json(self.base + "/api/config")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["strategies"]), 3)
        self.assertAlmostEqual(payload["cost"]["cost_per_pod_hour"], 0.10)
        self.assertEqual(payload["slo"]["latency_ms"], 200)

    def test_health_reports_the_prometheus_connection(self):
        status, payload = get_json(self.base + "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["prometheus"]["available"])
        self.assertEqual(payload["dashboard"], "ok")

    def test_summary_contains_the_metric_cards(self):
        status, payload = get_json(self.base + "/api/summary?window=30m")
        self.assertEqual(status, 200)
        self.assertTrue(payload["available"])
        self.assertIn("pace-hpa", payload["strategies"])
        strategy = payload["strategies"]["pace-hpa"]
        for field in ("pods", "cpu", "memory", "request_rate", "latency", "slo", "cost"):
            self.assertIn(field, strategy)
        self.assertGreater(payload["totals"]["pods"], 0)
        self.assertIsNotNone(payload["totals"]["cost_per_hour"])

    def test_series_returns_the_chart_data(self):
        status, payload = get_json(self.base + "/api/series?window=30m")
        self.assertEqual(status, 200)
        self.assertTrue(payload["available"])
        self.assertIn("request_rate", payload["signals"])
        points = payload["signals"]["request_rate"]["pace-hpa"]
        self.assertTrue(points)
        self.assertEqual(len(points[0]), 2)

    def test_live_evaluation_returns_the_numbers(self):
        status, payload = get_json(self.base + "/api/evaluations/live?window=30m")
        self.assertEqual(status, 200)
        self.assertTrue(payload["available"])
        self.assertTrue(payload["results"])
        row = payload["results"][0]
        self.assertIn("pod_hours", row)
        self.assertIn("slo_violation_seconds", row)
        self.assertIn("estimated_cost", row)

    def test_evaluation_endpoint_works_without_exported_runs(self):
        status, payload = get_json(self.base + "/api/evaluations")
        self.assertEqual(status, 200)
        self.assertIn("results_dir", payload)
        self.assertIn("rows", payload)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Tests for the dashboard's Prometheus client.

They run against the test double in ``fake_prometheus.py`` (a real HTTP
server speaking the Prometheus API), so no cluster and no Prometheus install
is needed.

Run with:
    python -m unittest discover -s monitoring/dashboard/tests -v
"""

import os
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
import prometheus as prom  # noqa: E402


class FakeServer:
    def __init__(self):
        self.server = fake_prometheus.build_server("127.0.0.1", 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self):
        host, port = self.server.server_address[0], self.server.server_address[1]
        return "http://%s:%d" % (host, port)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        return False


class WindowTests(unittest.TestCase):
    def test_windows_are_converted_to_seconds(self):
        now = 1_000_000.0
        start, end = prom.window_bounds("30m", now=now)
        self.assertAlmostEqual(end, now)
        self.assertAlmostEqual(end - start, 1800.0)
        start, end = prom.window_bounds("2h", now=now)
        self.assertAlmostEqual(end - start, 7200.0)
        start, end = prom.window_bounds("45s", now=now)
        self.assertAlmostEqual(end - start, 45.0)

    def test_unknown_window_falls_back_to_thirty_minutes(self):
        start, end = prom.window_bounds("nonsense", now=1000.0)
        self.assertAlmostEqual(end - start, 1800.0)


class ClientTests(unittest.TestCase):
    def test_query_range_returns_series(self):
        with FakeServer() as fake:
            client = prom.PrometheusClient(fake.url, timeout=5)
            now = time.time()
            series = client.query_range("pace:pods_running:by_strategy", now - 600, now, 15)
        self.assertEqual(len(series), 3)
        self.assertTrue(series[0]["points"])

    def test_group_by_strategy(self):
        with FakeServer() as fake:
            client = prom.PrometheusClient(fake.url, timeout=5)
            now = time.time()
            series = client.query_range("pace:pods_running:by_strategy", now - 600, now, 15)
            grouped = prom.group_by_strategy(series)
        self.assertIn("pace-hpa", grouped)
        self.assertIn("pace-costaware", grouped)

    def test_ping_reports_connection_state(self):
        with FakeServer() as fake:
            client = prom.PrometheusClient(fake.url, timeout=5)
            available, message = client.ping()
        self.assertTrue(available)
        self.assertEqual(message, "connected")

    def test_ping_reports_a_failure_without_raising(self):
        client = prom.PrometheusClient("http://127.0.0.1:1", timeout=1)
        available, message = client.ping()
        self.assertFalse(available)
        self.assertIn("cannot reach Prometheus", message)


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "prometheus": {"step_s": 15},
            "queries": {
                "pods": {
                    "recording_rule": "pace:pods_running:by_strategy",
                    "fallback": "sum by (strategy) (kube_pod_status_phase)",
                },
                "latency_p95": {
                    "recording_rule": "pace:request_latency_p95:by_strategy",
                    "fallback": "histogram_quantile(0.95, sum by (strategy, le) (rate(pace_app_http_request_duration_seconds_bucket[5m])))",
                },
            },
        }

    def test_snapshot_contains_every_signal(self):
        with FakeServer() as fake:
            client = prom.PrometheusClient(fake.url, timeout=5)
            snapshot = prom.collect_snapshot(client, self.config, window="30m")
        self.assertIn("pods", snapshot["signals"])
        self.assertIn("latency_p95", snapshot["signals"])
        self.assertTrue(snapshot["signals"]["pods"]["series"])

    def test_recording_rule_is_preferred_over_the_fallback(self):
        with FakeServer() as fake:
            client = prom.PrometheusClient(fake.url, timeout=5)
            snapshot = prom.collect_snapshot(client, self.config, window="30m")
        self.assertEqual(snapshot["signals"]["pods"]["source"], "recording_rule")

    def test_fallback_is_used_when_the_rule_returns_nothing(self):
        config = {
            "prometheus": {"step_s": 15},
            "queries": {
                "pods": {
                    "recording_rule": "a_rule_that_matches_nothing",
                    "fallback": "sum by (strategy) (kube_pod_status_phase)",
                }
            },
        }
        with FakeServer() as fake:
            client = prom.PrometheusClient(fake.url, timeout=5)
            snapshot = prom.collect_snapshot(client, config, window="30m")
        self.assertEqual(snapshot["signals"]["pods"]["source"], "fallback")
        self.assertTrue(snapshot["signals"]["pods"]["series"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

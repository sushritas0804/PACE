"""Tests for the PACE evaluation tooling.

They cover the exporter (against a fake Prometheus HTTP API) and the maths of
the results calculator (pod-hours, SLO violation time, estimated cost,
scaling lag) with a deterministic fixture.

Run with:
    python -m unittest discover -s monitoring/evaluation/tests -v
"""

import json
import os
import sys
import tempfile
import threading
import unittest

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

TESTS_DIR = Path(__file__).resolve().parent
EVALUATION_DIR = TESTS_DIR.parent
MONITORING_DIR = EVALUATION_DIR.parent

if str(EVALUATION_DIR) not in sys.path:
    sys.path.insert(0, str(EVALUATION_DIR))

import compute_results  # noqa: E402
import export_metrics  # noqa: E402

CONFIG_PATH = EVALUATION_DIR / "config.json"

EPOCH = 1760000000.0
STEP = 15.0
SAMPLES = 41  # 0 s .. 600 s


def timestamps():
    return [EPOCH + index * STEP for index in range(SAMPLES)]


def pods_for(strategy):
    """Pod count per strategy: the three shapes the comparison is about."""
    points = []
    for timestamp in timestamps():
        if strategy == "pace-hpa":
            value = 2 if timestamp < EPOCH + 300 else 8
        elif strategy == "pace-ml":
            value = 2 if timestamp < EPOCH + 150 else 7
        else:
            value = 2 if timestamp < EPOCH + 150 else 4
        points.append((timestamp, float(value)))
    return points


def latency_for(strategy):
    points = []
    for timestamp in timestamps():
        if strategy == "pace-hpa":
            value = 100.0 if timestamp < EPOCH + 300 else 800.0
        elif strategy == "pace-ml":
            if timestamp < EPOCH + 150:
                value = 100.0
            elif timestamp < EPOCH + 300:
                value = 300.0
            else:
                value = 150.0
        else:
            value = 100.0 if timestamp < EPOCH + 150 else 180.0
        points.append((timestamp, value))
    return points


def request_rate_for(strategy):
    return [(timestamp, 5.0 if timestamp < EPOCH + 150 else 150.0) for timestamp in timestamps()]


def error_ratio_for(strategy):
    return [(timestamp, 0.0) for timestamp in timestamps()]


def build_fixture_series():
    series = {}
    for strategy in ("pace-hpa", "pace-ml", "pace-costaware"):
        series[strategy] = {
            "pods": pods_for(strategy),
            "latency_p95": latency_for(strategy),
            "request_rate": request_rate_for(strategy),
            "error_ratio": error_ratio_for(strategy),
        }
    return series


class FakePrometheusHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        query = params.get("query", [""])[0]
        self.server.queries.append(query)
        responses = self.server.responses
        payload = responses.get(query)
        if payload is None:
            payload = {
                "status": "success",
                "data": {"resultType": "matrix", "result": []},
            }
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakePrometheus:
    def __init__(self, responses):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakePrometheusHandler)
        self.server.daemon_threads = True
        self.server.responses = responses
        self.server.queries = []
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


def prometheus_payload(series):
    """Build a Prometheus range-query payload from {strategy: [(ts, value)]}."""
    result = []
    for strategy, points in sorted(series.items()):
        result.append(
            {
                "metric": {"strategy": strategy},
                "values": [[int(timestamp), "%.6f" % value] for timestamp, value in points],
            }
        )
    return {"status": "success", "data": {"resultType": "matrix", "result": result}}


class PodHoursTests(unittest.TestCase):
    def test_constant_pod_count(self):
        points = [(0.0, 2.0), (3600.0, 2.0)]
        self.assertAlmostEqual(compute_results.compute_pod_hours(points), 2.0)

    def test_trapezoidal_integral(self):
        points = [(0.0, 2.0), (1800.0, 2.0), (3600.0, 8.0)]
        # 1800 s at 2 pods + 1800 s at 5 pods average = 3600 + 9000 pod-seconds
        self.assertAlmostEqual(compute_results.compute_pod_hours(points), 12600.0 / 3600.0)

    def test_single_sample_is_zero(self):
        self.assertEqual(compute_results.compute_pod_hours([(0.0, 4.0)]), 0.0)


class ViolationSecondsTests(unittest.TestCase):
    def test_no_violation(self):
        latency = [(0.0, 10.0), (60.0, 20.0)]
        self.assertEqual(compute_results.compute_violation_seconds(latency, [], 200.0, 0.01)[0], 0.0)

    def test_latency_violation(self):
        latency = [(0.0, 100.0), (60.0, 300.0)]
        seconds, window = compute_results.compute_violation_seconds(latency, [], 200.0, 0.01)
        self.assertEqual(seconds, 60.0)
        self.assertEqual(window, 60.0)

    def test_error_ratio_violation(self):
        latency = [(0.0, 10.0), (60.0, 20.0)]
        errors = [(0.0, 0.0), (60.0, 0.5)]
        seconds, _ = compute_results.compute_violation_seconds(latency, errors, 200.0, 0.01)
        self.assertEqual(seconds, 60.0)

    def test_window_is_reported_even_without_violations(self):
        latency = [(0.0, 10.0), (30.0, 10.0), (60.0, 10.0)]
        seconds, window = compute_results.compute_violation_seconds(latency, [], 200.0, 0.01)
        self.assertEqual(seconds, 0.0)
        self.assertEqual(window, 60.0)


class ScalingLagTests(unittest.TestCase):
    def test_lag_is_measured_from_the_spike_to_the_first_scale_up(self):
        pods = [(0.0, 2.0), (100.0, 2.0), (200.0, 6.0), (300.0, 6.0)]
        rates = [(0.0, 5.0), (100.0, 100.0), (200.0, 100.0), (300.0, 100.0)]
        lag = compute_results.compute_scaling_lag(pods, rates, 0.1)
        self.assertAlmostEqual(lag, 100.0)

    def test_no_lag_when_pods_scale_with_the_spike(self):
        pods = [(0.0, 2.0), (100.0, 6.0), (200.0, 6.0)]
        rates = [(0.0, 5.0), (100.0, 100.0), (200.0, 100.0)]
        lag = compute_results.compute_scaling_lag(pods, rates, 0.1)
        self.assertAlmostEqual(lag, 0.0)

    def test_no_lag_without_traffic(self):
        self.assertIsNone(compute_results.compute_scaling_lag([(0.0, 2.0)], [], 0.1))


class EvaluateTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        self.series = build_fixture_series()

    def _signals(self, strategy):
        return {
            signal: points
            for signal, points in self.series[strategy].items()
        }

    def test_pod_hours_per_strategy(self):
        results = {r["strategy"]: r for r in compute_results.evaluate(self._all_signals(), self.config)}
        # Trapezoidal integral of the pod count over the 600 s window.
        # hpa:        19 intervals at 2 pods + one step interval (2->8) + 20 intervals at 8
        #             = 570 + 75 + 2400 = 3045 pod-seconds
        # ml:         9 intervals at 2 + one step interval (2->7) + 30 intervals at 7
        #             = 270 + 67.5 + 3150 = 3487.5 pod-seconds
        # cost-aware: 9 intervals at 2 + one step interval (2->4) + 30 intervals at 4
        #             = 270 + 45 + 1800 = 2115 pod-seconds
        self.assertAlmostEqual(results["pace-hpa"]["pod_hours"], 3045.0 / 3600.0, places=4)
        self.assertAlmostEqual(results["pace-ml"]["pod_hours"], 3487.5 / 3600.0, places=4)
        self.assertAlmostEqual(results["pace-costaware"]["pod_hours"], 2115.0 / 3600.0, places=4)

    def test_slo_violation_seconds_per_strategy(self):
        results = {r["strategy"]: r for r in compute_results.evaluate(self._all_signals(), self.config)}
        self.assertAlmostEqual(results["pace-hpa"]["slo_violation_seconds"], 315.0, places=3)
        self.assertAlmostEqual(results["pace-ml"]["slo_violation_seconds"], 165.0, places=3)
        self.assertAlmostEqual(results["pace-costaware"]["slo_violation_seconds"], 0.0, places=3)

    def test_estimated_cost_follows_the_cost_model(self):
        results = {r["strategy"]: r for r in compute_results.evaluate(self._all_signals(), self.config)}
        cost_per_pod_hour = self.config["cost"]["cost_per_pod_hour"]
        for result in results.values():
            self.assertAlmostEqual(
                result["estimated_cost"], result["pod_hours"] * cost_per_pod_hour, places=3
            )

    def test_scaling_lag_per_strategy(self):
        results = {r["strategy"]: r for r in compute_results.evaluate(self._all_signals(), self.config)}
        self.assertAlmostEqual(results["pace-hpa"]["scaling_lag_seconds"], 150.0, places=3)
        self.assertAlmostEqual(results["pace-ml"]["scaling_lag_seconds"], 0.0, places=3)
        self.assertAlmostEqual(results["pace-costaware"]["scaling_lag_seconds"], 0.0, places=3)

    def test_results_table_contains_every_strategy(self):
        results = compute_results.evaluate(self._all_signals(), self.config)
        table = compute_results.render_results_table(results, self.config)
        for strategy in ("pace-hpa", "pace-ml", "pace-costaware"):
            self.assertIn(strategy, table)
        self.assertIn("Pod-hours", table)
        self.assertIn("SLO violation", table)
        self.assertIn("Estimated cost", table)

    def _all_signals(self):
        grouped = {}
        for strategy, signals in self.series.items():
            for signal, points in signals.items():
                grouped.setdefault(signal, {})[strategy] = points
        return grouped


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        self.fixture = build_fixture_series()

    def signal_series(self, signal):
        """{strategy: [(timestamp, value)]} for one signal."""
        return {strategy: signals[signal] for strategy, signals in self.fixture.items()}

    def test_export_writes_series_and_manifest(self):
        responses = {}
        for signal in ("pods", "request_rate", "latency_p95", "error_ratio"):
            rule = self.config["signals"][signal]["recording_rule"]
            responses[rule] = prometheus_payload(self.signal_series(signal))

        with FakePrometheus(responses) as fake:
            with tempfile.TemporaryDirectory() as folder:
                code = export_metrics.main(
                    [
                        "--url",
                        fake.url,
                        "--start",
                        str(EPOCH),
                        "--end",
                        str(EPOCH + 600),
                        "--out",
                        folder,
                        "--label",
                        "unit-test",
                    ]
                )
                self.assertEqual(code, 0)
                series_path = os.path.join(folder, "series.csv")
                manifest_path = os.path.join(folder, "manifest.json")
                self.assertTrue(os.path.exists(series_path))
                self.assertTrue(os.path.exists(manifest_path))
                manifest = json.loads(open(manifest_path, "r", encoding="utf-8").read())
                self.assertEqual(manifest["label"], "unit-test")
                self.assertEqual(manifest["window_seconds"], 600.0)
                self.assertIn("pods", manifest["signals"])
                self.assertEqual(manifest["signals"]["pods"]["source"], "recording_rule")
                self.assertEqual(sorted(manifest["signals"]["pods"]["strategies"]), sorted(self.fixture))

    def test_export_falls_back_to_the_raw_query(self):
        responses = {
            self.config["signals"]["pods"]["fallback_query"]: prometheus_payload(
                self.signal_series("pods")
            )
        }
        with FakePrometheus(responses) as fake:
            with tempfile.TemporaryDirectory() as folder:
                code = export_metrics.main(
                    [
                        "--url",
                        fake.url,
                        "--start",
                        str(EPOCH),
                        "--end",
                        str(EPOCH + 600),
                        "--out",
                        folder,
                    ]
                )
                self.assertEqual(code, 0)
                manifest = json.loads(
                    open(os.path.join(folder, "manifest.json"), "r", encoding="utf-8").read()
                )
                self.assertEqual(manifest["signals"]["pods"]["source"], "fallback_query")
                self.assertTrue(any("recording_rule" in attempt[0] for attempt in manifest["signals"]["pods"]["attempts"]))

    def test_export_reports_missing_signals(self):
        with FakePrometheus({}) as fake:
            with tempfile.TemporaryDirectory() as folder:
                code = export_metrics.main(
                    [
                        "--url",
                        fake.url,
                        "--start",
                        str(EPOCH),
                        "--end",
                        str(EPOCH + 600),
                        "--out",
                        folder,
                    ]
                )
                self.assertEqual(code, 0)
                manifest = json.loads(
                    open(os.path.join(folder, "manifest.json"), "r", encoding="utf-8").read()
                )
                self.assertEqual(manifest["signals"]["pods"]["strategies"], [])


class ComputeFromCsvTests(unittest.TestCase):
    def test_end_to_end_from_a_csv_fixture(self):
        fixture = build_fixture_series()
        with tempfile.TemporaryDirectory() as folder:
            csv_path = os.path.join(folder, "series.csv")
            with open(csv_path, "w", encoding="utf-8", newline="") as handle:
                handle.write("signal,strategy,timestamp,timestamp_unix,value\n")
                for signal, points in fixture["pace-hpa"].items():
                    for timestamp, value in points:
                        handle.write(
                            "%s,pace-hpa,%s,%.3f,%.6f\n"
                            % (signal, export_metrics.iso(timestamp), timestamp, value)
                        )
            code = compute_results.main(["--input", folder])
            self.assertEqual(code, 0)
            table = open(os.path.join(folder, "results_table.md"), "r", encoding="utf-8").read()
            self.assertIn("pace-hpa", table)
            results = json.loads(open(os.path.join(folder, "results.json"), "r", encoding="utf-8").read())
            self.assertEqual(len(results["results"]), 1)
            self.assertAlmostEqual(results["results"][0]["pod_hours"], 3045.0 / 3600.0, places=4)


if __name__ == "__main__":
    unittest.main(verbosity=2)

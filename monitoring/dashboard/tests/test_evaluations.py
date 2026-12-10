"""Tests for the dashboard's evaluation numbers.

They check the two sources of numbers the dashboard shows:

* the **live** evaluation (computed from the series Prometheus is serving),
* the **exported runs** (real ``results.json`` artefacts on disk).

Run with:
    python -m unittest discover -s monitoring/dashboard/tests -v
"""

import json
import os
import sys
import tempfile
import unittest

from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
DASHBOARD_DIR = TESTS_DIR.parent

for path in (str(DASHBOARD_DIR), str(TESTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import evaluations  # noqa: E402

CONFIG = {
    "slo": {"latency_ms": 200, "error_rate": 0.01},
    "cost": {"cost_per_pod_hour": 0.10, "currency": "$", "pod_capacity_rps": 20.0},
    "scaling_lag": {"spike_threshold_ratio": 0.1},
}


def _points(values, start=1_700_000_000.0, step=15.0):
    return [[start + index * step, value] for index, value in enumerate(values)]


def _snapshot(pods, latency, rate, errors):
    return {
        "signals": {
            "pods": {"series": {"pace-hpa": pods}},
            "latency_p95": {"series": {"pace-hpa": latency}},
            "request_rate": {"series": {"pace-hpa": rate}},
            "error_ratio": {"series": {"pace-hpa": errors}},
            "cpu_cores": {"series": {"pace-hpa": pods}},
        }
    }


class LiveEvaluationTests(unittest.TestCase):
    def test_pod_hours_are_computed_for_the_window(self):
        pods = _points([2.0] * 20 + [8.0] * 20)
        snapshot = _snapshot(pods, _points([50.0] * 40), _points([5.0] * 40), _points([0.0] * 40))
        results = evaluations.live_evaluation(snapshot, CONFIG)
        self.assertEqual(len(results), 1)
        row = results[0]
        # 20 samples at 2 pods + 20 samples at 8 pods, 15 s apart
        expected = (2 * 285 + (2 + 8) / 2 * 15 + 8 * 285) / 3600.0
        self.assertAlmostEqual(row["pod_hours"], expected, places=3)

    def test_cost_uses_the_dashboard_cost_model(self):
        pods = _points([2.0] * 40)
        snapshot = _snapshot(pods, _points([50.0] * 40), _points([5.0] * 40), _points([0.0] * 40))
        row = evaluations.live_evaluation(snapshot, CONFIG)[0]
        self.assertAlmostEqual(row["estimated_cost"], row["pod_hours"] * 0.10, places=4)

    def test_slo_violation_seconds_are_counted(self):
        latency = _points([50.0] * 20 + [400.0] * 20)
        snapshot = _snapshot(_points([2.0] * 40), latency, _points([5.0] * 40), _points([0.0] * 40))
        row = evaluations.live_evaluation(snapshot, CONFIG)[0]
        self.assertGreater(row["slo_violation_seconds"], 0)

    def test_empty_snapshot_returns_no_rows(self):
        self.assertEqual(evaluations.live_evaluation({"signals": {}}, CONFIG), [])


class ExportedRunTests(unittest.TestCase):
    def _write_run(self, folder, label, pod_hours):
        run_dir = os.path.join(folder, label)
        os.makedirs(run_dir, exist_ok=True)
        payload = {
            "label": label,
            "window": {"start": "2026-12-09T10:00:00Z", "end": "2026-12-09T10:30:00Z", "seconds": 1800},
            "config": {"slo": CONFIG["slo"], "cost": CONFIG["cost"]},
            "results": [
                {
                    "strategy": "pace-hpa",
                    "pod_hours": pod_hours,
                    "mean_pods": 3.0,
                    "max_pods": 8,
                    "slo_violation_seconds": 120.0,
                    "slo_violation_ratio": 0.07,
                    "estimated_cost": pod_hours * 0.1,
                    "peak_request_rate": 150.0,
                    "latency_p95_max_ms": 260.0,
                    "scaling_lag_seconds": 45.0,
                }
            ],
        }
        with open(os.path.join(run_dir, "results.json"), "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def test_runs_are_read_from_the_results_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_run(folder, "run-1", 0.8)
            self._write_run(folder, "run-2", 0.5)
            runs = evaluations.load_runs(folder)
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[0]["label"], "run-1")

    def test_comparison_table_uses_the_newest_run(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_run(folder, "run-1", 0.8)
            self._write_run(folder, "run-2", 0.5)
            table = evaluations.comparison_table(evaluations.load_runs(folder))
        self.assertTrue(table["available"])
        self.assertEqual(table["source"], "run-2")
        self.assertEqual(table["rows"][0]["pod_hours"], 0.5)
        self.assertEqual(len(table["runs"]), 2)

    def test_missing_results_directory_is_not_an_error(self):
        self.assertEqual(evaluations.load_runs("does-not-exist"), [])
        table = evaluations.comparison_table([])
        self.assertFalse(table["available"])
        self.assertEqual(table["rows"], [])

    def test_rows_are_sorted_by_pod_hours(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_run(folder, "run-1", 0.8)
            payload = json.load(open(os.path.join(folder, "run-1", "results.json"), "r", encoding="utf-8"))
            payload["results"].append({
                "strategy": "pace-costaware",
                "pod_hours": 0.2,
                "slo_violation_seconds": 0.0,
                "estimated_cost": 0.02,
            })
            json.dump(payload, open(os.path.join(folder, "run-1", "results.json"), "w", encoding="utf-8"))
            table = evaluations.comparison_table(evaluations.load_runs(folder))
        self.assertEqual(table["rows"][0]["strategy"], "pace-costaware")


if __name__ == "__main__":
    unittest.main(verbosity=2)

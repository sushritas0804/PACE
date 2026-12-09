"""Unit and integration tests for the PACE traffic generator.

Run with:
    python -m unittest discover -s traffic/tests -v
"""

import json
import os
import sys
import threading
import unittest

from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parents[1] / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

import loadgen  # noqa: E402
import mock_server  # noqa: E402

SCENARIO_PATH = str(Path(__file__).resolve().parents[1] / "scenarios" / "exam_portal.json")

SMALL_SCENARIO = {
    "name": "unit_test_scenario",
    "version": "0.0.1",
    "slo": {"latency_ms": 200, "error_rate": 0.01},
    "vusers_per_rps": 0.3,
    "endpoints": [
        {"method": "GET", "path": "/healthz", "weight": 70, "role": "probe"},
        {"method": "POST", "path": "/api/register", "weight": 30, "role": "register"},
    ],
    "phases": [
        {
            "name": "quiet",
            "type": "constant",
            "duration_s": 1.0,
            "target_rps": 5,
            "quiet": True,
        },
        {
            "name": "registration_spike",
            "type": "constant",
            "duration_s": 2.0,
            "target_rps": 40,
        },
    ],
}


class MockServerFixture:
    """Start the mock portal on an ephemeral port for the duration of a test."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.server = None
        self.thread = None

    def __enter__(self):
        self.server = mock_server.build_server(host="127.0.0.1", port=0, **self.kwargs)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    @property
    def url(self):
        host, port = self.server.server_address[0], self.server.server_address[1]
        return "http://%s:%d" % (host, port)

    def __exit__(self, exc_type, exc, tb):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        return False


class ScenarioFileTests(unittest.TestCase):
    def test_shipped_scenario_is_valid(self):
        scenario = loadgen.load_scenario(SCENARIO_PATH)
        self.assertEqual(scenario["name"], "exam_portal_registration_day")
        names = [phase["name"] for phase in scenario["phases"]]
        self.assertEqual(
            names, ["quiet", "ramp_to_registration", "registration_spike", "recovery"]
        )
        self.assertTrue(any(phase.get("quiet") for phase in scenario["phases"]))
        self.assertGreater(scenario["slo"]["latency_ms"], 0)
        self.assertGreater(scenario["vusers_per_rps"], 0)

    def test_shipped_scenario_endpoints_are_complete(self):
        scenario = loadgen.load_scenario(SCENARIO_PATH)
        total_weight = 0.0
        for endpoint in scenario["endpoints"]:
            self.assertIn(endpoint["method"], ("GET", "POST"))
            self.assertTrue(endpoint["path"].startswith("/"))
            self.assertGreater(endpoint["weight"], 0)
            total_weight += endpoint["weight"]
        self.assertGreater(total_weight, 0)

    def test_load_scenario_rejects_file_without_phases(self):
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump({"endpoints": [{"method": "GET", "path": "/", "weight": 1}]}, handle)
            path = handle.name
        try:
            with self.assertRaises(ValueError):
                loadgen.load_scenario(path)
        finally:
            os.unlink(path)


class PhaseExpansionTests(unittest.TestCase):
    def setUp(self):
        self.scenario = loadgen.load_scenario(SCENARIO_PATH)

    def test_scale_multiplies_every_duration(self):
        phases = loadgen.build_phases(self.scenario, scale=2.0)
        base = loadgen.build_phases(self.scenario, scale=1.0)
        for scaled, original in zip(phases, base):
            self.assertAlmostEqual(scaled.duration_s, original.duration_s * 2.0, places=6)

    def test_quiet_scale_only_stretches_the_quiet_phase(self):
        phases = loadgen.build_phases(self.scenario, scale=1.0, quiet_scale=10.0)
        by_name = {phase.name: phase for phase in phases}
        base = {phase.name: phase for phase in loadgen.build_phases(self.scenario)}
        self.assertAlmostEqual(
            by_name["quiet"].duration_s, base["quiet"].duration_s * 10.0, places=6
        )
        self.assertAlmostEqual(
            by_name["registration_spike"].duration_s,
            base["registration_spike"].duration_s,
            places=6,
        )

    def test_ramp_start_and_peak(self):
        phases = {p.name: p for p in loadgen.build_phases(self.scenario)}
        ramp = phases["ramp_to_registration"]
        self.assertAlmostEqual(ramp.start_rps, 5.0)
        self.assertAlmostEqual(ramp.peak_rps, 150.0)
        self.assertAlmostEqual(ramp.mean_rps, 77.5)

    def test_phase_rps_at_points(self):
        phase = loadgen.Phase(
            name="r", type="linear_ramp", duration_s=10.0, target_rps=100.0, from_rps=0.0
        )
        self.assertAlmostEqual(loadgen.phase_rps_at(phase, 0.0), 0.0)
        self.assertAlmostEqual(loadgen.phase_rps_at(phase, 5.0), 50.0)
        self.assertAlmostEqual(loadgen.phase_rps_at(phase, 10.0), 100.0)

    def test_vusers_scale_with_rate(self):
        phase = loadgen.Phase(name="s", type="constant", duration_s=1.0, target_rps=150.0)
        self.assertEqual(loadgen.vusers_for_phase(phase, 0.3), 45)
        tiny = loadgen.Phase(name="t", type="constant", duration_s=1.0, target_rps=1.0)
        self.assertEqual(loadgen.vusers_for_phase(tiny, 0.3), 1)


class ScheduleTests(unittest.TestCase):
    def test_constant_phase_schedules_expected_count(self):
        phase = loadgen.Phase(name="c", type="constant", duration_s=10.0, target_rps=5.0)
        times = loadgen.schedule_phase(phase)
        self.assertEqual(len(times), 50)
        # Requests are evenly spaced at 1/rps and start within one interval.
        self.assertAlmostEqual(times[0], 0.2, places=6)
        self.assertAlmostEqual(times[1] - times[0], 0.2, places=6)
        self.assertLessEqual(times[-1], 10.0 + 1e-9)

    def test_linear_ramp_matches_the_integral(self):
        phase = loadgen.Phase(
            name="r", type="linear_ramp", duration_s=20.0, target_rps=100.0, from_rps=0.0
        )
        times = loadgen.schedule_phase(phase)
        expected = 20.0 * (0.0 + 100.0) / 2.0
        self.assertAlmostEqual(len(times), expected, delta=1.0)

    def test_schedule_is_monotonic(self):
        phase = loadgen.Phase(
            name="r", type="linear_ramp", duration_s=10.0, target_rps=50.0, from_rps=5.0
        )
        times = loadgen.schedule_phase(phase)
        self.assertEqual(times, sorted(times))


class StatisticsTests(unittest.TestCase):
    def test_percentile_matches_known_values(self):
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        self.assertAlmostEqual(loadgen.percentile(values, 50), 3.0)
        self.assertAlmostEqual(loadgen.percentile(values, 0), 1.0)
        self.assertAlmostEqual(loadgen.percentile(values, 100), 5.0)
        self.assertAlmostEqual(loadgen.percentile(values, 95), 4.8)

    def test_percentile_of_empty_input_is_zero(self):
        self.assertEqual(loadgen.percentile([], 95), 0.0)

    def test_latency_stats_keys(self):
        stats = loadgen.latency_stats([10.0, 20.0, 30.0])
        self.assertEqual(stats["count"], 3)
        self.assertAlmostEqual(stats["mean_ms"], 20.0)
        self.assertAlmostEqual(stats["max_ms"], 30.0)

    def test_latency_stats_of_empty_input(self):
        stats = loadgen.latency_stats([])
        self.assertEqual(stats["count"], 0)
        self.assertEqual(stats["p95_ms"], 0.0)


class EndpointTests(unittest.TestCase):
    def test_weighted_selection_respects_weights(self):
        import random

        endpoints = [
            {"method": "GET", "path": "/a", "weight": 90},
            {"method": "GET", "path": "/b", "weight": 10},
        ]
        rng = random.Random(7)
        counts = {"/a": 0, "/b": 0}
        for _ in range(10000):
            counts[loadgen.pick_endpoint(endpoints, rng)["path"]] += 1
        self.assertGreater(counts["/a"], counts["/b"] * 5)

    def test_render_body_resolves_tokens(self):
        import random

        body = {"student_id": "{{student_id}}", "exam": "BCS586"}
        rendered = loadgen.render_body(body, random.Random(1))
        self.assertIn("BCS586", rendered)
        self.assertNotIn("{{student_id}}", rendered)

    def test_render_body_without_body_returns_none(self):
        self.assertIsNone(loadgen.render_body(None, __import__("random").Random(1)))


class SummaryTests(unittest.TestCase):
    def _records(self):
        return [
            loadgen.Record(t_s=0.1, phase_index=0, latency_ms=10.0, status=200, error=None, endpoint="/", ok=True),
            loadgen.Record(t_s=0.5, phase_index=0, latency_ms=300.0, status=200, error=None, endpoint="/", ok=True),
            loadgen.Record(t_s=1.2, phase_index=1, latency_ms=50.0, status=500, error=None, endpoint="/", ok=False),
        ]

    def test_timeline_buckets_by_second(self):
        timeline = loadgen.build_timeline(self._records(), 3.0)
        self.assertEqual(len(timeline), 3)
        self.assertEqual(timeline[0]["requests"], 2)
        self.assertEqual(timeline[1]["requests"], 1)
        self.assertEqual(timeline[2]["requests"], 0)

    def test_timeline_marks_violating_buckets(self):
        timeline = loadgen.build_timeline(self._records(), 3.0)
        self.assertGreater(timeline[0]["p95_ms"], 200)
        self.assertLess(timeline[1]["p95_ms"], 200)

    def test_phase_report_counts_errors_and_violations(self):
        phase = loadgen.Phase(name="p", type="constant", duration_s=2.0, target_rps=1.0)
        report = loadgen.phase_report(phase, 0, self._records(), 200.0, 0.3)
        self.assertEqual(report["requests"], 2)
        self.assertEqual(report["errors"], 0)
        self.assertEqual(report["slo"]["requests_over_threshold"], 1)
        self.assertAlmostEqual(report["slo"]["violation_ratio"], 0.5, places=4)

    def test_phase_report_counts_failures_in_the_other_phase(self):
        phase = loadgen.Phase(name="q", type="constant", duration_s=2.0, target_rps=1.0)
        report = loadgen.phase_report(phase, 1, self._records(), 200.0, 0.3)
        self.assertEqual(report["requests"], 1)
        self.assertEqual(report["errors"], 1)
        self.assertAlmostEqual(report["slo"]["error_ratio"], 1.0, places=4)


class MaxWorkerTests(unittest.TestCase):
    def test_pool_covers_the_rate_times_latency_budget(self):
        phase = loadgen.Phase(name="s", type="constant", duration_s=10.0, target_rps=150.0)
        # 150 rps with a 200 ms budget needs 30 concurrent requests; the pool
        # must be at least that, with a safety factor and a floor of 2x VUs.
        workers = loadgen.max_workers_for_phase(phase, 0.3, 0.2)
        self.assertGreaterEqual(workers, 60)

    def test_explicit_override_wins(self):
        phase = loadgen.Phase(name="s", type="constant", duration_s=10.0, target_rps=150.0)
        self.assertEqual(loadgen.max_workers_for_phase(phase, 0.3, 0.2, override=7), 7)


class EndToEndMockTests(unittest.TestCase):
    def test_run_scenario_against_the_mock_portal(self):
        with MockServerFixture(base_latency_ms=2.0, jitter_ms=2.0) as fixture:
            summary = loadgen.run_scenario(
                scenario=SMALL_SCENARIO,
                target=fixture.url,
                seed=42,
                quiet=True,
            )
        totals = summary["totals"]
        self.assertGreater(totals["requests"], 50)
        self.assertEqual(totals["errors"], 0)
        self.assertGreater(totals["latency_ms"]["p95_ms"], 0.0)
        self.assertEqual([phase["name"] for phase in summary["phases"]], ["quiet", "registration_spike"])
        # The spike phase must offer roughly 8x the request rate of the quiet phase.
        quiet, spike = summary["phases"]
        self.assertGreater(spike["achieved_rps"], quiet["achieved_rps"] * 3)
        self.assertGreater(len(summary["timeline"]), 2)

    def test_planned_rate_is_offered_even_when_the_server_is_slow(self):
        """A slow server must not throttle the client: the rate is open model."""
        slow_scenario = {
            "name": "slow_server",
            "slo": {"latency_ms": 200, "error_rate": 0.01},
            "vusers_per_rps": 0.05,
            "endpoints": [{"method": "GET", "path": "/healthz", "weight": 100}],
            "phases": [
                {"name": "spike", "type": "constant", "duration_s": 3.0, "target_rps": 20}
            ],
        }
        with MockServerFixture(base_latency_ms=120.0, jitter_ms=0.0) as fixture:
            summary = loadgen.run_scenario(
                scenario=slow_scenario,
                target=fixture.url,
                seed=5,
                quiet=True,
            )
        phase = summary["phases"][0]
        self.assertEqual(phase["planned_rps_mean"], 20.0)
        self.assertGreater(phase["achieved_rps_ratio"], 0.9)
        self.assertFalse(phase["saturated"])
        self.assertEqual(summary["warnings"], [])

    def test_saturation_is_reported_when_the_target_cannot_be_offered(self):
        """With a hard worker cap the shortfall is visible, not silent."""
        blocked_scenario = {
            "name": "blocked",
            "slo": {"latency_ms": 200, "error_rate": 0.01},
            "vusers_per_rps": 0.05,
            "endpoints": [{"method": "GET", "path": "/healthz", "weight": 100}],
            "phases": [
                {"name": "spike", "type": "constant", "duration_s": 3.0, "target_rps": 20}
            ],
        }
        with MockServerFixture(base_latency_ms=400.0, jitter_ms=0.0) as fixture:
            summary = loadgen.run_scenario(
                scenario=blocked_scenario,
                target=fixture.url,
                seed=5,
                quiet=True,
                max_workers=2,
            )
        phase = summary["phases"][0]
        self.assertTrue(phase["saturated"])
        self.assertLess(phase["achieved_rps_ratio"], 0.9)
        self.assertTrue(summary["warnings"])

    def test_mock_latency_degradation_is_bounded(self):
        """The mock must not diverge: latency is capped at base * (1 + degrade)."""
        bounded_scenario = {
            "name": "bounded",
            "slo": {"latency_ms": 200, "error_rate": 0.01},
            "vusers_per_rps": 0.3,
            "endpoints": [{"method": "GET", "path": "/healthz", "weight": 100}],
            "phases": [
                {"name": "spike", "type": "constant", "duration_s": 2.0, "target_rps": 30}
            ],
        }
        with MockServerFixture(
            base_latency_ms=10.0, jitter_ms=0.0, degrade=5.0, max_concurrency=4
        ) as fixture:
            summary = loadgen.run_scenario(
                scenario=bounded_scenario,
                target=fixture.url,
                seed=5,
                quiet=True,
            )
        # Without the cap the queueing model diverges and latency explodes.
        self.assertLess(summary["totals"]["latency_ms"]["max_ms"], 500.0)

    def test_run_scenario_records_mock_failures(self):
        with MockServerFixture(base_latency_ms=1.0, jitter_ms=0.0, error_rate=1.0) as fixture:
            summary = loadgen.run_scenario(
                scenario=SMALL_SCENARIO,
                target=fixture.url,
                seed=1,
                quiet=True,
            )
        self.assertGreater(summary["totals"]["errors"], 0)
        self.assertGreater(summary["totals"]["error_rate"], 0.0)

    def test_summary_and_timeline_can_be_written(self):
        import socket
        import tempfile

        # Bind and release a port so the connection is refused straight away.
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
        probe.close()

        tiny_scenario = json.loads(json.dumps(SMALL_SCENARIO))
        tiny_scenario["phases"] = [
            {"name": "quiet", "type": "constant", "duration_s": 0.5, "target_rps": 5, "quiet": True},
            {"name": "registration_spike", "type": "constant", "duration_s": 0.5, "target_rps": 20},
        ]

        with tempfile.TemporaryDirectory() as folder:
            summary = loadgen.run_scenario(
                scenario=tiny_scenario,
                target="http://127.0.0.1:%d" % closed_port,
                seed=3,
                timeout=0.5,
                quiet=True,
            )
            json_path = os.path.join(folder, "run.json")
            csv_path = os.path.join(folder, "run_timeline.csv")
            loadgen.write_summary(summary, json_path)
            loadgen.write_timeline_csv(summary, csv_path)
            with open(json_path, "r", encoding="utf-8") as handle:
                reloaded = json.load(handle)
            self.assertEqual(reloaded["meta"]["tool"], "pace-loadgen")
            with open(csv_path, "r", encoding="utf-8") as handle:
                header = handle.readline().strip()
            self.assertEqual(header, "t_s,requests,errors,rps,p50_ms,p95_ms,p99_ms,max_ms")


if __name__ == "__main__":
    unittest.main(verbosity=2)

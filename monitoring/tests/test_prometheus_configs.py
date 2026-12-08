"""Tests for the PACE monitoring configuration files.

They check that the Prometheus configuration, the recording rules, the alert
rules and the Grafana provisioning are well formed and agree with each other
(metric names, labels, strategy label, SLO constants).

Run with:
    python -m unittest discover -s monitoring/tests -v
"""

import json
import os
import sys
import unittest

from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
MONITORING_DIR = TESTS_DIR.parent
REPO_ROOT = MONITORING_DIR.parent

if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import yaml_lite  # noqa: E402

PROMETHEUS_YML = MONITORING_DIR / "prometheus" / "prometheus.yml"
RECORDING_RULES = MONITORING_DIR / "prometheus" / "rules" / "pace-recording-rules.yml"
ALERT_RULES = MONITORING_DIR / "prometheus" / "rules" / "pace-alerts.yml"
DATASOURCE_YML = MONITORING_DIR / "grafana" / "provisioning" / "datasources" / "prometheus.yml"
DASHBOARD_PROVISIONING = MONITORING_DIR / "grafana" / "provisioning" / "dashboards" / "dashboards.yml"
EVALUATION_CONFIG = MONITORING_DIR / "evaluation" / "config.json"

EXPECTED_JOBS = [
    "prometheus",
    "kubernetes-nodes",
    "kubernetes-cadvisor",
    "kubernetes-pods",
    "kubernetes-service-endpoints",
    "kube-state-metrics",
    "pace-app",
]


class PrometheusConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = yaml_lite.load_file(str(PROMETHEUS_YML))

    def test_top_level_sections(self):
        for key in ("global", "rule_files", "scrape_configs"):
            self.assertIn(key, self.config)

    def test_scrape_interval_is_short_enough_for_the_spike(self):
        self.assertEqual(self.config["global"]["scrape_interval"], "15s")
        self.assertEqual(self.config["global"]["evaluation_interval"], "15s")

    def test_rule_files_point_at_the_project_rules(self):
        rule_files = self.config["rule_files"]
        self.assertEqual(len(rule_files), 2)
        self.assertTrue(any("pace-recording-rules.yml" in entry for entry in rule_files))
        self.assertTrue(any("pace-alerts.yml" in entry for entry in rule_files))

    def test_all_expected_jobs_are_present(self):
        jobs = [job["job_name"] for job in self.config["scrape_configs"]]
        for expected in EXPECTED_JOBS:
            self.assertIn(expected, jobs)

    def test_job_names_are_unique(self):
        jobs = [job["job_name"] for job in self.config["scrape_configs"]]
        self.assertEqual(len(jobs), len(set(jobs)))

    def test_app_job_maps_the_app_label_to_the_strategy_label(self):
        job = self._job("pace-app")
        relabels = job["relabel_configs"]
        self.assertTrue(
            any(
                rule.get("target_label") == "strategy"
                and rule.get("source_labels") == ["__meta_kubernetes_service_label_app"]
                for rule in relabels
            )
        )

    def test_kube_state_metrics_job_exposes_the_strategy_label(self):
        job = self._job("kube-state-metrics")
        relabels = job["metric_relabel_configs"]
        self.assertTrue(
            any(
                rule.get("target_label") == "strategy"
                and rule.get("source_labels") == ["label_app"]
                for rule in relabels
            )
        )

    def test_application_metrics_are_canonicalised(self):
        job = self._job("pace-app")
        replacements = [
            rule.get("replacement")
            for rule in job["metric_relabel_configs"]
            if rule.get("target_label") == "__name__"
        ]
        self.assertIn("pace_app_http_requests_total", replacements)
        self.assertTrue(any("pace_app_http_request_duration_seconds" in str(item) for item in replacements))

    def _job(self, name):
        for job in self.config["scrape_configs"]:
            if job["job_name"] == name:
                return job
        self.fail("job %s not found" % name)


class RecordingRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = yaml_lite.load_file(str(RECORDING_RULES))

    def _records(self):
        records = {}
        for group in self.rules["groups"]:
            for rule in group["rules"]:
                self.assertIn("record", rule)
                self.assertIn("expr", rule)
                records[rule["record"]] = rule["expr"]
        return records

    def test_expected_series_are_recorded(self):
        records = self._records()
        for name in (
            "pace:pods_running:by_strategy",
            "pace:pod_hours:rate1h",
            "pace:cpu_cores:by_strategy",
            "pace:request_rate:by_strategy",
            "pace:request_latency_p95:by_strategy",
            "pace:request_error_ratio:by_strategy",
            "pace:slo_violation:by_strategy",
            "pace:estimated_cost:per_hour",
        ):
            self.assertIn(name, records)

    def test_every_series_is_grouped_by_strategy(self):
        """A series is grouped by strategy directly or through a dependency."""
        records = self._records()

        def uses_strategy(name, seen=None):
            seen = seen or set()
            if name in seen:
                return False
            seen.add(name)
            expr = records[name]
            if "strategy" in expr:
                return True
            for other in records:
                if other != name and other in expr:
                    if uses_strategy(other, seen):
                        return True
            return False

        for name in records:
            self.assertTrue(uses_strategy(name), "%s does not use the strategy label" % name)

    def test_slo_constants_match_the_evaluation_config(self):
        with open(EVALUATION_CONFIG, "r", encoding="utf-8") as handle:
            config = json.load(handle)
        latency_threshold = config["slo"]["latency_ms"]
        error_threshold = config["slo"]["error_rate"]
        cost_per_pod_hour = config["cost"]["cost_per_pod_hour"]
        records = self._records()
        self.assertIn(str(latency_threshold), records["pace:slo_violation:by_strategy"])
        self.assertIn(str(error_threshold), records["pace:slo_violation:by_strategy"])
        self.assertIn(str(cost_per_pod_hour), records["pace:estimated_cost:per_hour"])

    def test_record_names_are_valid_prometheus_identifiers(self):
        for name in self._records():
            self.assertRegex(name, r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")


class AlertRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = yaml_lite.load_file(str(ALERT_RULES))

    def test_alerts_have_the_required_fields(self):
        names = []
        for group in self.rules["groups"]:
            for rule in group["rules"]:
                self.assertIn("alert", rule)
                self.assertIn("expr", rule)
                self.assertIn("for", rule)
                self.assertIn("labels", rule)
                self.assertIn("annotations", rule)
                self.assertIn("summary", rule["annotations"])
                names.append(rule["alert"])
        for expected in ("PACEHighLatency", "PACESLOBurning", "PACENoMetrics"):
            self.assertIn(expected, names)


class GrafanaProvisioningTests(unittest.TestCase):
    def test_datasource_uses_the_prometheus_uid(self):
        datasource = yaml_lite.load_file(str(DATASOURCE_YML))
        entry = datasource["datasources"][0]
        self.assertEqual(entry["type"], "prometheus")
        self.assertEqual(entry["uid"], "prometheus")
        self.assertTrue(entry["isDefault"])
        self.assertIn("url", entry)

    def test_dashboard_provider_points_at_the_dashboard_folder(self):
        provider = yaml_lite.load_file(str(DASHBOARD_PROVISIONING))
        entry = provider["providers"][0]
        self.assertEqual(entry["type"], "file")
        self.assertIn("path", entry["options"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

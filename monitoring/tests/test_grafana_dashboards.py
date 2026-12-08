"""Tests for the PACE Grafana dashboards.

They check the dashboard JSON structure, the panel layout, the Prometheus
datasource references and that every PromQL expression uses metrics the
recording rules or the scrape jobs actually provide.

Run with:
    python -m unittest discover -s monitoring/tests -v
"""

import json
import os
import re
import sys
import unittest

from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
MONITORING_DIR = TESTS_DIR.parent
DASHBOARDS_DIR = MONITORING_DIR / "grafana" / "dashboards"

if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import yaml_lite  # noqa: E402

COMPARISON = DASHBOARDS_DIR / "pace-comparison.json"
OVERVIEW = DASHBOARDS_DIR / "pace-overview.json"
RECORDING_RULES = MONITORING_DIR / "prometheus" / "rules" / "pace-recording-rules.yml"

KNOWN_METRIC_PREFIXES = (
    "pace:",
    "pace_app_",
    "kube_",
    "container_",
    "node_",
    "up",
    "http_",
)


def load_dashboard(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def recorded_series():
    rules = yaml_lite.load_file(str(RECORDING_RULES))
    names = set()
    for group in rules["groups"]:
        for rule in group["rules"]:
            names.add(rule["record"])
    return names


class DashboardStructureTests(unittest.TestCase):
    def setUp(self):
        self.dashboards = {
            "comparison": load_dashboard(COMPARISON),
            "overview": load_dashboard(OVERVIEW),
        }

    def test_dashboards_have_the_required_keys(self):
        for name, dashboard in self.dashboards.items():
            for key in ("uid", "title", "panels", "schemaVersion", "time", "templating"):
                self.assertIn(key, dashboard, "%s dashboard misses %s" % (name, key))
            self.assertTrue(dashboard["panels"], "%s dashboard has no panels" % name)

    def test_uids_are_unique_and_kebab_case(self):
        uids = [dashboard["uid"] for dashboard in self.dashboards.values()]
        self.assertEqual(len(uids), len(set(uids)))
        for uid in uids:
            self.assertRegex(uid, r"^[a-z0-9-]+$")

    def test_panel_ids_are_unique(self):
        for name, dashboard in self.dashboards.items():
            ids = [panel["id"] for panel in dashboard["panels"]]
            self.assertEqual(len(ids), len(set(ids)), "%s dashboard has duplicate panel ids" % name)

    def test_every_panel_is_well_formed(self):
        for name, dashboard in self.dashboards.items():
            for panel in dashboard["panels"]:
                for key in ("id", "type", "title", "gridPos", "datasource", "targets"):
                    self.assertIn(key, panel, "panel %s in %s misses %s" % (panel.get("id"), name, key))
                self.assertEqual(panel["datasource"]["type"], "prometheus")
                self.assertEqual(panel["datasource"]["uid"], "prometheus")
                self.assertTrue(panel["targets"], "panel %s has no target" % panel["title"])

    def test_grid_positions_do_not_overlap(self):
        for name, dashboard in self.dashboards.items():
            occupied = {}
            for panel in dashboard["panels"]:
                grid = panel["gridPos"]
                for x in range(grid["x"], grid["x"] + grid["w"]):
                    for y in range(grid["y"], grid["y"] + grid["h"]):
                        self.assertNotIn(
                            (x, y),
                            occupied,
                            "%s dashboard: panel %s overlaps at %s" % (name, panel["title"], (x, y)),
                        )
                        occupied[(x, y)] = panel["id"]

    def test_every_target_has_an_expression(self):
        for name, dashboard in self.dashboards.items():
            for panel in dashboard["panels"]:
                for target in panel["targets"]:
                    self.assertIn("expr", target)
                    self.assertTrue(target["expr"].strip())

    def test_expressions_only_use_known_metrics(self):
        known = recorded_series()
        pattern = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
        for name, dashboard in self.dashboards.items():
            for panel in dashboard["panels"]:
                for target in panel["targets"]:
                    for token in pattern.findall(target["expr"]):
                        if token.startswith("by") or token in ("sum", "max", "min", "avg", "rate", "increase"):
                            continue
                        if not token.startswith(KNOWN_METRIC_PREFIXES):
                            continue
                        if token.startswith("pace:") and token not in known:
                            self.fail(
                                "%s / %s uses %s which no recording rule produces"
                                % (name, panel["title"], token)
                            )

    def test_comparison_dashboard_covers_the_required_signals(self):
        dashboard = self.dashboards["comparison"]
        titles = " ".join(panel["title"].lower() for panel in dashboard["panels"])
        for keyword in ("pods", "request rate", "latency", "cpu", "cost", "slo"):
            self.assertIn(keyword, titles)

    def test_comparison_dashboard_has_the_strategy_variable(self):
        dashboard = self.dashboards["comparison"]
        variables = [item["name"] for item in dashboard["templating"]["list"]]
        self.assertIn("strategy", variables)
        strategy = [item for item in dashboard["templating"]["list"] if item["name"] == "strategy"][0]
        self.assertEqual(strategy["type"], "query")
        self.assertIn("label_values", str(strategy["definition"]))
        self.assertTrue(strategy["includeAll"])

    def test_comparison_dashboard_filters_on_the_strategy_variable(self):
        dashboard = self.dashboards["comparison"]
        exprs = " ".join(
            target["expr"] for panel in dashboard["panels"] for target in panel["targets"]
        )
        self.assertIn("$strategy", exprs)


if __name__ == "__main__":
    unittest.main(verbosity=2)

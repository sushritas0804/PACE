"""Evaluation numbers for the PACE dashboard.

The maths (pod-hours, SLO violation time, estimated cost, scaling lag) is not
re-implemented here: ``monitoring/evaluation/compute_results.py`` already owns
it and is reused as-is, with the dashboard's own cost model and SLO thresholds
(``monitoring/dashboard/config.json``) fed into it.

Two kinds of numbers are produced:

* **live** - computed from the series Prometheus is serving right now, for the
  window shown on the dashboard;
* **runs** - the exported comparison results of previous runs
  (``monitoring/results/<label>/results.json``), i.e. real artefacts on disk.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_EVALUATION_DIR = os.path.normpath(os.path.join(_HERE, os.pardir, "evaluation"))
if _EVALUATION_DIR not in sys.path:
    sys.path.insert(0, _EVALUATION_DIR)

import compute_results  # noqa: E402  (reuse, do not re-implement)

# Signals the live evaluation needs, mapped to the dashboard signal names.
LIVE_SIGNAL_MAP = {
    "pods": "pods",
    "latency_p95": "latency_p95",
    "request_rate": "request_rate",
    "error_ratio": "error_ratio",
    "cpu_cores": "cpu_cores",
}


def evaluation_config(dashboard_config: Dict[str, Any]) -> Dict[str, Any]:
    """Build the config shape that ``compute_results`` expects."""
    return {
        "slo": dashboard_config.get("slo", {}),
        "cost": dashboard_config.get("cost", {}),
        "scaling_lag": {"spike_threshold_ratio": 0.1},
    }


def live_evaluation(snapshot: Dict[str, Any], dashboard_config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Compute the evaluation numbers for the window that is on screen."""
    signals = snapshot.get("signals", {})
    grouped: Dict[str, Dict[str, List[Any]]] = {}
    for target, source in LIVE_SIGNAL_MAP.items():
        entry = signals.get(source)
        if not entry:
            continue
        for strategy, points in entry.get("series", {}).items():
            grouped.setdefault(target, {})[strategy] = points
    if not grouped:
        return []
    return compute_results.evaluate(grouped, evaluation_config(dashboard_config))


def load_runs(results_dir: str) -> List[Dict[str, Any]]:
    """Read every exported run (results.json) from the results directory."""
    runs: List[Dict[str, Any]] = []
    if not results_dir or not os.path.isdir(results_dir):
        return runs
    for label in sorted(os.listdir(results_dir)):
        path = os.path.join(results_dir, label, "results.json")
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            continue
        results = payload.get("results") or []
        if not results:
            continue
        runs.append(
            {
                "label": payload.get("label") or label,
                "window": payload.get("window"),
                "config": payload.get("config"),
                "results": results,
            }
        )
    runs.sort(key=lambda run: (run.get("window") or {}).get("start") or "")
    return runs


def comparison_table(runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Build the strategy comparison table from the exported runs.

    When several runs exist the newest one is used as the comparison set and
    the older ones are kept as history, so the table always shows one row per
    strategy with the numbers of the most recent run.
    """
    if not runs:
        return {"available": False, "rows": [], "runs": [], "source": None}
    latest = runs[-1]
    rows = []
    for result in latest["results"]:
        rows.append(
            {
                "strategy": result.get("strategy"),
                "pod_hours": result.get("pod_hours"),
                "mean_pods": result.get("mean_pods"),
                "max_pods": result.get("max_pods"),
                "slo_violation_seconds": result.get("slo_violation_seconds"),
                "slo_violation_ratio": result.get("slo_violation_ratio"),
                "estimated_cost": result.get("estimated_cost"),
                "peak_request_rate": result.get("peak_request_rate"),
                "latency_p95_max_ms": result.get("latency_p95_max_ms"),
                "scaling_lag_seconds": result.get("scaling_lag_seconds"),
            }
        )
    rows.sort(key=lambda row: (row.get("pod_hours") is None, row.get("pod_hours")))
    return {
        "available": True,
        "source": latest["label"],
        "window": latest.get("window"),
        "rows": rows,
        "runs": [
            {
                "label": run["label"],
                "window": run.get("window"),
                "strategies": [item.get("strategy") for item in run["results"]],
            }
            for run in runs
        ],
    }


def summarise_for_ui(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Trim the evaluation result blocks to the fields the UI renders."""
    fields = (
        "strategy",
        "pod_hours",
        "mean_pods",
        "max_pods",
        "slo_violation_seconds",
        "slo_violation_minutes",
        "slo_violation_ratio",
        "estimated_cost",
        "peak_request_rate",
        "latency_p95_max_ms",
        "error_ratio_max",
        "cpu_cores_mean",
        "scaling_lag_seconds",
    )
    trimmed: List[Dict[str, Any]] = []
    for result in results:
        trimmed.append({field: result.get(field) for field in fields})
    return trimmed

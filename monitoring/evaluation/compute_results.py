#!/usr/bin/env python3
"""Turn an exported PACE run into the numbers used in the project review.

Reads the tidy ``series.csv`` produced by ``export_metrics.py`` and computes,
per strategy:

* **pod-hours**  - trapezoidal integral of the running pod count over the
  window, divided by 3600;
* **SLO violation time** - seconds during which p95 latency was above the SLO
  threshold or the error ratio was above the SLO threshold;
* **estimated cost** - pod-hours x cost per pod-hour (from the cost model);
* **scaling lag** - seconds between the traffic spike starting and the pod
  count rising above the pre-spike baseline;
* supporting numbers: mean / max pods, peak request rate, latency percentiles.

The result is written as ``results.json``, ``results.csv`` and
``results_table.md`` (the table that goes into the project review).

Standard library only.

Usage
-----
    python monitoring/evaluation/compute_results.py --input monitoring/results/run-1
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "config.json")

Point = Tuple[float, float]


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def load_series(path: str) -> Dict[str, Dict[str, List[Point]]]:
    """Load series.csv into {signal: {strategy: [(timestamp, value), ...]}}."""
    series: Dict[str, Dict[str, List[Point]]] = {}
    with open(path, "r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            signal = row["signal"]
            strategy = row["strategy"]
            try:
                timestamp = float(row["timestamp_unix"])
                value = float(row["value"])
            except (TypeError, ValueError):
                continue
            series.setdefault(signal, {}).setdefault(strategy, []).append((timestamp, value))
    for signal in series:
        for strategy in series[signal]:
            series[signal][strategy].sort()
    return series


# --------------------------------------------------------------------------- #
# Math
# --------------------------------------------------------------------------- #
def compute_pod_hours(points: Sequence[Point]) -> float:
    """Pod-hours: area under the pod-count curve, in hours."""
    if len(points) < 2:
        return 0.0
    area = 0.0
    for index in range(len(points) - 1):
        t0, v0 = points[index]
        t1, v1 = points[index + 1]
        area += (t1 - t0) * (v0 + v1) / 2.0
    return area / 3600.0


def compute_violation_seconds(
    latency_points: Sequence[Point],
    error_points: Sequence[Point],
    latency_threshold_ms: float,
    error_threshold: float,
) -> Tuple[float, float]:
    """Return (violation seconds, observed window seconds).

    A sample interval counts as violating when either endpoint breaks the SLO.
    The two series are merged on their timestamps.
    """
    merged: Dict[float, Dict[str, Optional[float]]] = {}
    for timestamp, value in latency_points:
        merged.setdefault(timestamp, {"latency": None, "error": None})["latency"] = value
    for timestamp, value in error_points:
        merged.setdefault(timestamp, {"latency": None, "error": None})["error"] = value
    timeline = sorted(merged.items())
    if len(timeline) < 2:
        return 0.0, 0.0

    def breaks(entry: Dict[str, Optional[float]]) -> bool:
        latency = entry.get("latency")
        error = entry.get("error")
        if latency is not None and latency > latency_threshold_ms:
            return True
        if error is not None and error > error_threshold:
            return True
        return False

    violation_seconds = 0.0
    window_seconds = 0.0
    for index in range(len(timeline) - 1):
        (t0, e0), (t1, e1) = timeline[index], timeline[index + 1]
        interval = t1 - t0
        if interval <= 0:
            continue
        window_seconds += interval
        if breaks(e0) or breaks(e1):
            violation_seconds += interval
    return violation_seconds, window_seconds


def compute_scaling_lag(
    pod_points: Sequence[Point],
    request_points: Sequence[Point],
    spike_threshold_ratio: float,
) -> Optional[float]:
    """Seconds between the traffic spike starting and the pod count rising."""
    if len(pod_points) < 2 or len(request_points) < 2:
        return None
    peak_rate = max(value for _, value in request_points)
    if peak_rate <= 0:
        return None
    threshold = peak_rate * spike_threshold_ratio
    spike_start: Optional[float] = None
    for timestamp, value in request_points:
        if value >= threshold:
            spike_start = timestamp
            break
    if spike_start is None:
        return None
    before = [value for timestamp, value in pod_points if timestamp <= spike_start]
    baseline = min(before) if before else min(value for _, value in pod_points)
    target = baseline + 1
    for timestamp, value in pod_points:
        if timestamp >= spike_start and value >= target:
            return max(0.0, timestamp - spike_start)
    return None


def percentile(values: Sequence[float], p: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    k = (len(ordered) - 1) * (p / 100.0)
    lower = math.floor(k)
    upper = math.ceil(k)
    if lower == upper:
        return float(ordered[int(k)])
    return float(ordered[int(lower)] * (upper - k) + ordered[int(upper)] * (k - lower))


# --------------------------------------------------------------------------- #
# Per strategy evaluation
# --------------------------------------------------------------------------- #
def evaluate_strategy(
    strategy: str,
    signals: Dict[str, List[Point]],
    config: Dict[str, Any],
) -> Dict[str, Any]:
    slo = config.get("slo", {})
    cost_config = config.get("cost", {})
    lag_config = config.get("scaling_lag", {})
    latency_threshold = float(slo.get("latency_ms", 200))
    error_threshold = float(slo.get("error_rate", 0.01))
    cost_per_pod_hour = float(cost_config.get("cost_per_pod_hour", 1.0))
    spike_ratio = float(lag_config.get("spike_threshold_ratio", 0.1))

    pods = signals.get("pods", [])
    latency = signals.get("latency_p95", [])
    errors = signals.get("error_ratio", [])
    request_rate = signals.get("request_rate", [])
    cpu = signals.get("cpu_cores", [])

    pod_values = [value for _, value in pods]
    latency_values = [value for _, value in latency]
    error_values = [value for _, value in errors]
    rate_values = [value for _, value in request_rate]
    cpu_values = [value for _, value in cpu]

    pod_hours = compute_pod_hours(pods)
    violation_seconds, window_seconds = compute_violation_seconds(
        latency, errors, latency_threshold, error_threshold
    )
    lag = compute_scaling_lag(pods, request_rate, spike_ratio)

    result: Dict[str, Any] = {
        "strategy": strategy,
        "pod_hours": round(pod_hours, 4),
        "mean_pods": round(sum(pod_values) / len(pod_values), 3) if pod_values else None,
        "max_pods": max(pod_values) if pod_values else None,
        "min_pods": min(pod_values) if pod_values else None,
        "samples_pods": len(pods),
        "window_seconds": round(window_seconds, 2),
        "slo_violation_seconds": round(violation_seconds, 2),
        "slo_violation_ratio": round(violation_seconds / window_seconds, 5) if window_seconds else None,
        "slo_violation_minutes": round(violation_seconds / 60.0, 2),
        "estimated_cost": round(pod_hours * cost_per_pod_hour, 4),
        "cost_per_pod_hour": cost_per_pod_hour,
        "peak_request_rate": round(max(rate_values), 3) if rate_values else None,
        "mean_request_rate": round(sum(rate_values) / len(rate_values), 3) if rate_values else None,
        "latency_p95_mean_ms": round(sum(latency_values) / len(latency_values), 3) if latency_values else None,
        "latency_p95_max_ms": round(max(latency_values), 3) if latency_values else None,
        "error_ratio_mean": round(sum(error_values) / len(error_values), 5) if error_values else None,
        "error_ratio_max": round(max(error_values), 5) if error_values else None,
        "cpu_cores_mean": round(sum(cpu_values) / len(cpu_values), 4) if cpu_values else None,
        "cpu_cores_max": round(max(cpu_values), 4) if cpu_values else None,
        "scaling_lag_seconds": round(lag, 2) if lag is not None else None,
    }
    return result


def evaluate(series: Dict[str, Dict[str, List[Point]]], config: Dict[str, Any]) -> List[Dict[str, Any]]:
    strategies = set()
    for signal_series in series.values():
        strategies.update(signal_series.keys())
    results = []
    for strategy in sorted(strategies):
        signals = {
            signal: signal_series.get(strategy, [])
            for signal, signal_series in series.items()
        }
        results.append(evaluate_strategy(strategy, signals, config))
    return results


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def _fmt(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float) and value.is_integer() and digits == 0:
        return str(int(value))
    return ("%%.%df" % digits) % value


def render_results_table(
    results: Sequence[Dict[str, Any]],
    config: Dict[str, Any],
    window: Optional[Dict[str, Any]] = None,
) -> str:
    slo = config.get("slo", {})
    cost_config = config.get("cost", {})
    lines: List[str] = []
    lines.append("# PACE comparison results")
    lines.append("")
    if window:
        lines.append(
            "Window: %s to %s (%s s)" % (window.get("start"), window.get("end"), _fmt(window.get("seconds"), 0))
        )
    lines.append(
        "SLO: p95 latency < %s ms, error ratio < %s | Cost model: %s per pod-hour (%s)"
        % (
            _fmt(float(slo.get("latency_ms", 200)), 0),
            _fmt(float(slo.get("error_rate", 0.01)), 3),
            _fmt(float(cost_config.get("cost_per_pod_hour", 1.0)), 2),
            cost_config.get("currency", "units"),
        )
    )
    lines.append("")
    lines.append(
        "| Strategy | Pod-hours | Mean pods | Max pods | SLO violation (s) | SLO violation (%) "
        "| Estimated cost | Peak RPS | p95 latency (ms) | Scaling lag (s) |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for result in results:
        lines.append(
            "| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |"
            % (
                result["strategy"],
                _fmt(result["pod_hours"], 2),
                _fmt(result["mean_pods"], 2),
                _fmt(result["max_pods"], 0),
                _fmt(result["slo_violation_seconds"], 1),
                _fmt(
                    (result["slo_violation_ratio"] * 100.0)
                    if result["slo_violation_ratio"] is not None
                    else None,
                    2,
                ),
                _fmt(result["estimated_cost"], 2),
                _fmt(result["peak_request_rate"], 2),
                _fmt(result["latency_p95_max_ms"], 1),
                _fmt(result["scaling_lag_seconds"], 1),
            )
        )
    lines.append("")

    if len(results) >= 2:
        best_cost = min(results, key=lambda item: item["pod_hours"])
        worst_cost = max(results, key=lambda item: item["pod_hours"])
        violations = [r for r in results if r["slo_violation_seconds"] is not None]
        best_slo = min(violations, key=lambda item: item["slo_violation_seconds"]) if violations else None
        lines.append("## Summary")
        lines.append("")
        lines.append(
            "* Cheapest strategy: **%s** (%s pod-hours, %s cost units)."
            % (best_cost["strategy"], _fmt(best_cost["pod_hours"], 2), _fmt(best_cost["estimated_cost"], 2))
        )
        lines.append(
            "* Most expensive strategy: **%s** (%s pod-hours, %s cost units)."
            % (worst_cost["strategy"], _fmt(worst_cost["pod_hours"], 2), _fmt(worst_cost["estimated_cost"], 2))
        )
        if best_cost["pod_hours"] > 0 and worst_cost["pod_hours"] > 0:
            saving = (1.0 - best_cost["pod_hours"] / worst_cost["pod_hours"]) * 100.0
            lines.append("* Pod-hour saving of the cheapest against the most expensive: **%.1f%%**." % saving)
        if best_slo is not None:
            lines.append(
                "* Fewest SLO violations: **%s** (%s s)."
                % (best_slo["strategy"], _fmt(best_slo["slo_violation_seconds"], 1))
            )
        lines.append("")
    return "\n".join(lines)


def write_results_csv(path: str, results: Sequence[Dict[str, Any]]) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    if not results:
        return
    fieldnames = list(results[0].keys())
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for result in results:
            writer.writerow(result)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compute pod-hours, SLO violation time and cost from an exported PACE run."
    )
    parser.add_argument("--input", required=True, help="directory produced by export_metrics.py")
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--out", default=None, help="output directory (default: the input directory)")
    parser.add_argument("--label", default=None)
    args = parser.parse_args(argv)

    csv_path = os.path.join(args.input, "series.csv")
    if not os.path.exists(csv_path):
        print("error: %s not found - run export_metrics.py first" % csv_path, file=sys.stderr)
        return 2

    config = load_config(args.config)
    series = load_series(csv_path)
    results = evaluate(series, config)

    window: Optional[Dict[str, Any]] = None
    manifest_path = os.path.join(args.input, "manifest.json")
    if os.path.exists(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as handle:
            manifest = json.load(handle)
        window = {
            "start": manifest.get("window_start"),
            "end": manifest.get("window_end"),
            "seconds": manifest.get("window_seconds"),
        }

    out_dir = args.out or args.input
    os.makedirs(out_dir, exist_ok=True)
    table_path = os.path.join(out_dir, "results_table.md")
    results_json_path = os.path.join(out_dir, "results.json")
    results_csv_path = os.path.join(out_dir, "results.csv")

    table = render_results_table(results, config, window)
    with open(table_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(table)
    with open(results_json_path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(
            {
                "label": args.label,
                "config": {"slo": config.get("slo"), "cost": config.get("cost")},
                "window": window,
                "results": results,
            },
            handle,
            indent=2,
        )
        handle.write("\n")
    write_results_csv(results_csv_path, results)

    print(table)
    print("results table : %s" % table_path)
    print("results json  : %s" % results_json_path)
    print("results csv   : %s" % results_csv_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

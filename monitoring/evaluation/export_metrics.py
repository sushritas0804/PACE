#!/usr/bin/env python3
"""Export the metrics of one PACE comparison run from Prometheus.

Reads the recording rules (and falls back to the raw queries when a rule is
not loaded yet), writes the raw Prometheus responses plus a tidy CSV that the
results calculator consumes.

Standard library only.

Usage
-----
    python monitoring/evaluation/export_metrics.py --url http://localhost:9090 \
        --start 2026-12-08T10:00:00Z --end 2026-12-08T10:15:00Z --out monitoring/results/run-1

    # last 30 minutes, when the time is not given
    python monitoring/evaluation/export_metrics.py --out monitoring/results/run-1 --minutes 30
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
MONITORING_DIR = os.path.normpath(os.path.join(HERE, os.pardir))
DEFAULT_CONFIG = os.path.join(HERE, "config.json")
DEFAULT_RESULTS_DIR = os.path.join(MONITORING_DIR, "results")

SIGNAL_ORDER = ["pods", "cpu_cores", "request_rate", "latency_p95", "error_ratio"]


def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def parse_timestamp(value: str) -> float:
    """Parse an ISO-8601 timestamp (or a unix timestamp) into a unix time."""
    value = value.strip()
    if value.replace(".", "", 1).isdigit():
        return float(value)
    text = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(timespec="seconds")


class PrometheusClient:
    """Tiny Prometheus HTTP API client (stdlib only)."""

    def __init__(self, base_url: str, timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def query_range(self, query: str, start: float, end: float, step: float) -> Dict[str, Any]:
        params = urlencode(
            {
                "query": query,
                "start": "%.3f" % start,
                "end": "%.3f" % end,
                "step": "%.3f" % step,
            }
        )
        url = "%s/api/v1/query_range?%s" % (self.base_url, params)
        request = Request(url, headers={"Accept": "application/json"})
        with urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if payload.get("status") != "success":
            raise RuntimeError("prometheus error: %s" % payload.get("error", payload))
        return payload

    def query(self, query: str, timestamp: Optional[float] = None) -> Dict[str, Any]:
        params = {"query": query}
        if timestamp is not None:
            params["time"] = "%.3f" % timestamp
        url = "%s/api/v1/query?%s" % (self.base_url, urlencode(params))
        request = Request(url, headers={"Accept": "application/json"})
        with urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if payload.get("status") != "success":
            raise RuntimeError("prometheus error: %s" % payload.get("error", payload))
        return payload


def series_from_response(payload: Dict[str, Any]) -> List[Tuple[str, List[Tuple[float, float]]]]:
    """Convert a Prometheus range-query response into (strategy, points) pairs."""
    result: List[Tuple[str, List[Tuple[float, float]]]] = []
    for item in payload.get("data", {}).get("result", []):
        labels = item.get("metric", {}) or {}
        strategy = labels.get("strategy") or labels.get("app") or "unknown"
        points = [
            (float(timestamp), float(value))
            for timestamp, value in item.get("values", [])
            if value not in ("NaN", "+Inf", "-Inf")
        ]
        points.sort()
        result.append((strategy, points))
    result.sort(key=lambda entry: entry[0])
    return result


def export_signal(
    client: PrometheusClient,
    signal: str,
    signal_config: Dict[str, Any],
    start: float,
    end: float,
    step: float,
) -> Dict[str, Any]:
    """Query one signal, preferring the recording rule and falling back."""
    attempts: List[Tuple[str, str]] = []
    queries: List[str] = []
    recording_rule = signal_config.get("recording_rule")
    fallback = signal_config.get("fallback_query")
    if recording_rule:
        queries.append(("recording_rule", recording_rule))
    if fallback:
        queries.append(("fallback_query", fallback))
    last_error: Optional[str] = None
    for source, query in queries:
        try:
            payload = client.query_range(query, start, end, step)
        except (HTTPError, URLError, RuntimeError, TimeoutError, OSError) as exc:
            last_error = "%s: %s" % (type(exc).__name__, exc)
            attempts.append((source, last_error))
            continue
        series = series_from_response(payload)
        if series:
            attempts.append((source, "ok"))
            return {
                "signal": signal,
                "source": source,
                "query": query,
                "series": {strategy: points for strategy, points in series},
                "payload": payload,
                "attempts": attempts,
            }
        attempts.append((source, "empty result"))
    return {
        "signal": signal,
        "source": None,
        "query": queries[0][1] if queries else None,
        "series": {},
        "payload": None,
        "attempts": attempts,
        "error": last_error,
    }


def write_series_csv(path: str, results: Dict[str, Dict[str, Any]]) -> int:
    """Write the tidy CSV: signal,strategy,timestamp,value."""
    rows = 0
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["signal", "strategy", "timestamp", "timestamp_unix", "value"])
        for signal in SIGNAL_ORDER:
            result = results.get(signal)
            if not result:
                continue
            for strategy, points in sorted(result["series"].items()):
                for timestamp, value in points:
                    writer.writerow([signal, strategy, iso(timestamp), "%.3f" % timestamp, "%.6f" % value])
                    rows += 1
    return rows


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export the metrics of one PACE comparison run from Prometheus."
    )
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--url", default=None, help="Prometheus base URL (default: from the config file)")
    parser.add_argument("--start", default=None, help="window start (ISO-8601 or unix timestamp)")
    parser.add_argument("--end", default=None, help="window end (ISO-8601 or unix timestamp)")
    parser.add_argument("--minutes", type=float, default=30.0, help="window length when --start/--end are absent")
    parser.add_argument("--step", type=float, default=None, help="query step in seconds")
    parser.add_argument("--out", default=None, help="output directory (default: monitoring/results/run-<ts>)")
    parser.add_argument("--label", default=None, help="run label used in the manifest")
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--quiet", action="store_true", help="only print the output paths")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    prometheus_config = config.get("prometheus", {})
    url = args.url or prometheus_config.get("url", "http://localhost:9090")
    step = args.step if args.step is not None else float(prometheus_config.get("step_s", 15))
    timeout = args.timeout if args.timeout is not None else float(prometheus_config.get("timeout_s", 20))

    end = parse_timestamp(args.end) if args.end else time.time()
    start = parse_timestamp(args.start) if args.start else end - args.minutes * 60.0
    if start >= end:
        print("error: the window start must be before its end", file=sys.stderr)
        return 2

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    label = args.label or "run-%s" % timestamp
    out_dir = args.out or os.path.join(DEFAULT_RESULTS_DIR, label)
    raw_dir = os.path.join(out_dir, "raw")
    os.makedirs(raw_dir, exist_ok=True)

    client = PrometheusClient(url, timeout=timeout)
    results: Dict[str, Dict[str, Any]] = {}
    for signal in SIGNAL_ORDER:
        signal_config = config.get("signals", {}).get(signal, {})
        try:
            result = export_signal(client, signal, signal_config, start, end, step)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            print("error: cannot reach Prometheus at %s (%s)" % (url, exc), file=sys.stderr)
            return 3
        results[signal] = result
        payload = result.get("payload")
        if payload is not None:
            with open(os.path.join(raw_dir, "%s.json" % signal), "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
        status = "ok (%s)" % result["source"] if result["series"] else "NO DATA"
        if not args.quiet:
            print("%-14s %s" % (signal, status))

    csv_path = os.path.join(out_dir, "series.csv")
    rows = write_series_csv(csv_path, results)
    manifest = {
        "label": label,
        "prometheus_url": url,
        "window_start": iso(start),
        "window_end": iso(end),
        "window_seconds": end - start,
        "step_s": step,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "signals": {
            signal: {
                "source": result["source"],
                "query": result["query"],
                "strategies": sorted(result["series"].keys()),
                "points": sum(len(points) for points in result["series"].values()),
                "attempts": result["attempts"],
            }
            for signal, result in results.items()
        },
        "series_csv": csv_path,
        "rows": rows,
    }
    manifest_path = os.path.join(out_dir, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2)

    print("")
    if not args.quiet:
        print("window      : %s -> %s" % (manifest["window_start"], manifest["window_end"]))
    print("series csv  : %s (%d rows)" % (csv_path, rows))
    print("manifest    : %s" % manifest_path)
    missing = [signal for signal, result in results.items() if not result["series"]]
    if missing and not args.quiet:
        print("")
        print("WARNING: no data for: %s" % ", ".join(missing))
        print("         The results table cannot be produced for those signals.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

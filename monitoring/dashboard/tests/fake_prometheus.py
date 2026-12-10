"""Test double for the Prometheus HTTP API.

It exists so the dashboard can be developed, tested and rehearsed **without a
cluster**. The data it serves is synthetic and clearly labelled as such - it
is not a measurement of anything. For real numbers point the dashboard at the
Prometheus of the cluster (see README.md).

Standalone:
    python monitoring/dashboard/tests/fake_prometheus.py --port 9090
"""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

STRATEGIES = ["pace-hpa", "pace-ml", "pace-costaware"]

# (pods while quiet, pods during the spike, seconds into the spike when the
# strategy reacts) - the three shapes the comparison is about.
SHAPES = {
    "pace-hpa": {"quiet": 2, "spike": 8, "react_at": 45},
    "pace-ml": {"quiet": 2, "spike": 7, "react_at": 5},
    "pace-costaware": {"quiet": 2, "spike": 4, "react_at": 5},
}
LATENCY_PEAK = {"pace-hpa": 260.0, "pace-ml": 210.0, "pace-costaware": 150.0}


def _phase(timestamp: float, start: float, span: float) -> float:
    """0.0 = quiet, 1.0 = full spike."""
    relative = (timestamp - start) / span if span else 0.0
    if relative < 0.3:
        return 0.0
    if relative < 0.45:
        return (relative - 0.3) / 0.15
    if relative < 0.75:
        return 1.0
    return max(0.0, 1.0 - (relative - 0.75) / 0.25)


def _pods(strategy: str, timestamp: float, start: float, span: float) -> float:
    shape = SHAPES[strategy]
    load = _phase(timestamp, start, span)
    reacted = load > 0.05
    if not reacted:
        return float(shape["quiet"])
    if load < 0.2:
        return float(shape["quiet"])
    return float(shape["spike"])


def _series(kind: str, strategy: str, start: float, end: float, step: float) -> List[List[Any]]:
    points: List[List[Any]] = []
    timestamp = start
    span = max(end - start, 1.0)
    while timestamp <= end:
        load = _phase(timestamp, start, span)
        pods = _pods(strategy, timestamp, start, span)
        if kind == "pods":
            value = pods
        elif kind == "cpu_cores":
            value = pods * (0.12 + 0.28 * load)
        elif kind == "memory_bytes":
            value = pods * (95 * 1024 * 1024)
        elif kind == "request_rate":
            value = 5.0 + 145.0 * load
        elif kind == "latency":
            peak = LATENCY_PEAK[strategy]
            value = 35.0 + (peak - 35.0) * load
        elif kind == "error_ratio":
            value = 0.002 + 0.012 * max(0.0, load - 0.5) * 2.0
        elif kind == "slo_violation":
            peak = LATENCY_PEAK[strategy]
            value = 1.0 if ((35.0 + (peak - 35.0) * load) > 200.0) else 0.0
        else:
            value = 0.0
        points.append([int(timestamp), "%.6f" % value])
        timestamp += step
    return points


def classify(query: str) -> Optional[str]:
    """Work out which signal a PromQL expression asks for."""
    text = (query or "").lower()
    if "vector(1)" in text:
        return None
    # the recording rules of monitoring/prometheus/rules/pace-recording-rules.yml
    if "pace:pods_running" in text:
        return "pods"
    if "pace:cpu_cores" in text:
        return "cpu_cores"
    if "pace:memory_bytes" in text:
        return "memory_bytes"
    if "pace:request_rate" in text:
        return "request_rate"
    if "pace:request_latency" in text:
        return "latency"
    if "pace:request_error_ratio" in text:
        return "error_ratio"
    if "pace:slo_violation" in text:
        return "slo_violation"
    # the raw fallback queries
    if "bool" in text and "histogram_quantile" in text:
        return "slo_violation"
    if "histogram_quantile" in text:
        return "latency"
    if "kube_pod_status_phase" in text:
        return "pods"
    if "container_cpu_usage_seconds_total" in text:
        return "cpu_cores"
    if "container_memory_working_set_bytes" in text:
        return "memory_bytes"
    if "pace_app_http_requests_total" in text and "5.." in text:
        return "error_ratio"
    if "pace_app_http_requests_total" in text:
        return "request_rate"
    return None


class FakePrometheusHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        if getattr(self.server, "verbose", False):
            print("[fake-prometheus] " + (fmt % args))

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        query = params.get("query", [""])[0]

        if parsed.path == "/-/healthy":
            body = b"Prometheus is Healthy.\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        kind = classify(query)
        result: List[Dict[str, Any]] = []
        if kind:
            now = time.time()
            if parsed.path == "/api/v1/query_range":
                start = float(params.get("start", ["%f" % (now - 1800)])[0])
                end = float(params.get("end", ["%f" % now])[0])
                step = float(params.get("step", ["15"])[0])
            else:
                start = float(params.get("time", ["%f" % now])[0]) - step_of(params)
                end = float(params.get("time", ["%f" % now])[0])
                step = step_of(params)
            for strategy in STRATEGIES:
                result.append(
                    {
                        "metric": {"strategy": strategy},
                        "values": _series(kind, strategy, start, end, step),
                    }
                )

        payload = {
            "status": "success",
            "data": {"resultType": "matrix", "result": result},
        }
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def step_of(params: Dict[str, List[str]]) -> float:
    try:
        return float(params.get("step", ["15"])[0])
    except (TypeError, ValueError):
        return 15.0


def build_server(host: str = "127.0.0.1", port: int = 9090, verbose: bool = False) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), FakePrometheusHandler)
    server.daemon_threads = True
    server.verbose = verbose
    return server


def main() -> int:
    parser = argparse.ArgumentParser(description="Test double for the Prometheus HTTP API.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9090)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    server = build_server(args.host, args.port, args.verbose)
    print("=" * 70)
    print("TEST DOUBLE - fake Prometheus (synthetic data, NOT a measurement)")
    print("=" * 70)
    print("  http://%s:%d" % (args.host, args.port))
    print("  point the dashboard at it: monitoring/dashboard/config.json -> prometheus.url")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Exam-portal stub application used to rehearse the PACE traffic workflow.

This is *not* the project sample application (that lives in ``app/`` and is
owned by another team member). It is a small stand-in that reproduces the
behaviour PACE needs to observe:

* a handful of realistic endpoints (home, browse questions, register, login,
  health probe);
* service latency that degrades as in-flight concurrency grows, so a traffic
  spike produces the latency curve we want to measure;
* optional random failures, so error-rate SLO handling can be exercised;
* a ``/metrics`` endpoint in Prometheus exposition format, so the monitoring
  stack can be rehearsed against it before the Kubernetes cluster exists.

Standard library only.

Usage
-----
    python traffic/python/mock_server.py --port 8080
    python traffic/python/mock_server.py --port 8080 --base-latency-ms 20 \
        --jitter-ms 15 --degrade 2.0 --max-concurrency 30 --error-rate 0.02
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Sequence, Tuple

TOOL_NAME = "pace-mock-server"
TOOL_VERSION = "1.0.0"

LATENCY_BUCKETS: Tuple[float, ...] = (
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0,
)

QUESTIONS = [
    {"id": 1, "title": "Which protocol resolves names to IP addresses?"},
    {"id": 2, "title": "What is the default HPA stabilisation window?"},
    {"id": 3, "title": "Which metric is the most common autoscaling trigger?"},
    {"id": 4, "title": "What does a Prometheus counter allow?"},
    {"id": 5, "title": "Which dashboard tool reads Prometheus?"},
]


class Metrics:
    """Thread-safe request counters and latency histograms."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.inflight = 0
        self.total_requests = 0
        self.total_errors = 0
        self.counts: Dict[Tuple[str, str], int] = {}
        self.buckets: Dict[Tuple[str, str], List[int]] = {}
        self.sums: Dict[Tuple[str, str], float] = {}

    def observe(self, method: str, path: str, duration_s: float, ok: bool) -> None:
        key = (method, path)
        with self._lock:
            self.inflight -= 1
            self.total_requests += 1
            if not ok:
                self.total_errors += 1
            self.counts[key] = self.counts.get(key, 0) + 1
            self.sums[key] = self.sums.get(key, 0.0) + duration_s
            hist = self.buckets.setdefault(key, [0] * len(LATENCY_BUCKETS))
            for index, edge in enumerate(LATENCY_BUCKETS):
                if duration_s <= edge:
                    hist[index] += 1

    def enter(self) -> None:
        with self._lock:
            self.inflight += 1

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "inflight": self.inflight,
                "total_requests": self.total_requests,
                "total_errors": self.total_errors,
                "counts": {"%s %s" % key: value for key, value in self.counts.items()},
                "sums": {"%s %s" % key: value for key, value in self.sums.items()},
                "buckets": {"%s %s" % key: value for key, value in self.buckets.items()},
            }

    def render_prometheus(self) -> str:
        with self._lock:
            lines: List[str] = []
            lines.append("# HELP pace_mock_inflight_requests Requests currently being handled.")
            lines.append("# TYPE pace_mock_inflight_requests gauge")
            lines.append("pace_mock_inflight_requests %d" % self.inflight)
            lines.append("# HELP pace_mock_http_requests_total HTTP requests handled by the mock portal.")
            lines.append("# TYPE pace_mock_http_requests_total counter")
            for (method, path), value in sorted(self.counts.items()):
                lines.append(
                    'pace_mock_http_requests_total{method="%s",endpoint="%s"} %d' % (method, path, value)
                )
            lines.append("# HELP pace_mock_http_request_errors_total Failed HTTP requests.")
            lines.append("# TYPE pace_mock_http_requests_errors_total counter")
            lines.append("pace_mock_http_request_errors_total %d" % self.total_errors)
            lines.append("# HELP pace_mock_http_request_duration_seconds Server side handling latency.")
            lines.append("# TYPE pace_mock_http_request_duration_seconds histogram")
            for (method, path), hist in sorted(self.buckets.items()):
                cumulative = 0
                for index, edge in enumerate(LATENCY_BUCKETS):
                    cumulative += hist[index]
                    lines.append(
                        'pace_mock_http_request_duration_seconds_bucket{method="%s",endpoint="%s",le="%s"} %d'
                        % (method, path, edge, cumulative)
                    )
                lines.append(
                    'pace_mock_http_request_duration_seconds_bucket{method="%s",endpoint="%s",le="+Inf"} %d'
                    % (method, path, sum(hist))
                )
                lines.append(
                    'pace_mock_http_request_duration_seconds_sum{method="%s",endpoint="%s"} %.6f'
                    % (method, path, self.sums.get((method, path), 0.0))
                )
                lines.append(
                    'pace_mock_http_request_duration_seconds_count{method="%s",endpoint="%s"} %d'
                    % (method, path, sum(hist))
                )
        return "\n".join(lines) + "\n"


class MockPortalHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "%s/%s" % (TOOL_NAME, TOOL_VERSION)
    # TCP_NODELAY: http.server leaves Nagle's algorithm on, so the small header
    # and body writes wait for the peer's delayed ACK. That adds up to 40 ms
    # per request and caps the mock far below the load the generator offers.
    disable_nagle_algorithm = True

    # Injected by build_server().
    metrics: Metrics
    base_latency_ms: float
    jitter_ms: float
    degrade: float
    max_concurrency: int
    error_rate: float
    seed: Optional[int]

    # -- helpers ----------------------------------------------------------- #
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - quiet by default
        if getattr(self.server, "verbose", False):
            sys.stderr.write("[mock] " + (fmt % args) + "\n")

    def _delay(self) -> float:
        """Service time for one request: base + concurrency degradation + jitter.

        The degradation factor is capped at full load (``max_concurrency``).
        Without the cap the queueing model diverges: latency grows with
        concurrency, which raises the concurrency again (Little's law), and the
        server never recovers. With the cap the mock shows a realistic rise in
        latency up to ``base * (1 + degrade)`` and then stays stable.
        """
        inflight = self.server.metrics.inflight  # type: ignore[attr-defined]
        load = min(inflight / float(max(1, self.server.max_concurrency)), 1.0)  # type: ignore[attr-defined]
        delay_ms = (
            self.server.base_latency_ms * (1.0 + self.server.degrade * load)  # type: ignore[attr-defined]
            + self.server.rng.uniform(0.0, self.server.jitter_ms)  # type: ignore[attr-defined]
        )
        return max(0.0, delay_ms) / 1000.0

    def _respond(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: int, payload: Dict[str, Any]) -> None:
        self._respond(status, json.dumps(payload).encode("utf-8"))

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return b""
        return self.rfile.read(length)

    # -- request handling -------------------------------------------------- #
    def _handle(self, method: str, path: str) -> None:
        started = time.perf_counter()
        self.server.metrics.enter()  # type: ignore[attr-defined]
        status = 200
        ok = True
        try:
            time.sleep(self._delay())
            if self.server.error_rate and self.server.rng.random() < self.server.error_rate:  # type: ignore[attr-defined]
                ok = False
                status = 503
                self._json(503, {"status": "unavailable", "reason": "injected failure"})
                return
            if path == "/" and method == "GET":
                body = (
                    b"<html><head><title>PACE Exam Portal (mock)</title></head>"
                    b"<body><h1>PACE Exam Portal</h1><p>Registration is open.</p></body></html>"
                )
                self._respond(200, body, "text/html; charset=utf-8")
            elif path == "/healthz" and method == "GET":
                self._respond(200, b"ok", "text/plain; charset=utf-8")
            elif path == "/api/questions" and method == "GET":
                self._json(200, {"questions": QUESTIONS, "count": len(QUESTIONS)})
            elif path == "/api/register" and method == "POST":
                self._read_body()
                self._json(201, {"status": "registered", "registration_id": self.server.rng.randint(1000, 9999)})  # type: ignore[attr-defined]
            elif path == "/api/login" and method == "POST":
                self._read_body()
                self._json(200, {"status": "ok", "token": "mock-token"})
            elif path == "/api/submit" and method == "POST":
                self._read_body()
                self._json(200, {"status": "submitted"})
            elif path == "/metrics" and method == "GET":
                self._respond(200, self.server.metrics.render_prometheus().encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")  # type: ignore[attr-defined]
            elif path == "/__stats" and method == "GET":
                self._json(200, self.server.metrics.snapshot())  # type: ignore[attr-defined]
            else:
                ok = False
                status = 404
                self._json(404, {"status": "not found", "path": path})
        finally:
            duration = time.perf_counter() - started
            self.server.metrics.observe(method, path, duration, ok)  # type: ignore[attr-defined]

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self._handle("GET", self.path.split("?")[0])

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        self._handle("POST", self.path.split("?")[0])

    def do_HEAD(self) -> None:  # noqa: N802 - http.server API
        self._handle("GET", self.path.split("?")[0])


def build_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    base_latency_ms: float = 15.0,
    jitter_ms: float = 10.0,
    degrade: float = 1.5,
    max_concurrency: int = 40,
    error_rate: float = 0.0,
    seed: Optional[int] = None,
    verbose: bool = False,
) -> ThreadingHTTPServer:
    """Create the mock portal HTTP server (not started)."""
    metrics = Metrics()
    server = ThreadingHTTPServer((host, port), MockPortalHandler)
    server.daemon_threads = True
    # The default listen backlog of 5 is far too small for a load test: new
    # connections would queue in the kernel and show up as multi second
    # latencies that have nothing to do with the modelled service time.
    server.request_queue_size = 256
    server.metrics = metrics  # type: ignore[attr-defined]
    server.base_latency_ms = base_latency_ms  # type: ignore[attr-defined]
    server.jitter_ms = jitter_ms  # type: ignore[attr-defined]
    server.degrade = degrade  # type: ignore[attr-defined]
    server.max_concurrency = max_concurrency  # type: ignore[attr-defined]
    server.error_rate = error_rate  # type: ignore[attr-defined]
    server.rng = random.Random(seed)  # type: ignore[attr-defined]
    server.verbose = verbose  # type: ignore[attr-defined]
    return server


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PACE mock exam-portal server (standard library only).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--base-latency-ms", type=float, default=15.0, help="baseline service time")
    parser.add_argument("--jitter-ms", type=float, default=10.0, help="uniform jitter added to the service time")
    parser.add_argument("--degrade", type=float, default=1.5, help="latency multiplier at full concurrency")
    parser.add_argument("--max-concurrency", type=float, default=40, help="concurrency that counts as full load")
    parser.add_argument("--error-rate", type=float, default=0.0, help="probability of returning HTTP 503")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    server = build_server(
        host=args.host,
        port=args.port,
        base_latency_ms=args.base_latency_ms,
        jitter_ms=args.jitter_ms,
        degrade=args.degrade,
        max_concurrency=int(args.max_concurrency),
        error_rate=args.error_rate,
        seed=args.seed,
        verbose=args.verbose,
    )
    host, port = server.server_address[0], server.server_address[1]
    print("%s %s listening on http://%s:%d" % (TOOL_NAME, TOOL_VERSION, host, port))
    print("  GET  /                 mock home page")
    print("  GET  /healthz          health probe")
    print("  GET  /api/questions    question list")
    print("  POST /api/register     registration")
    print("  POST /api/login        login")
    print("  GET  /metrics          Prometheus exposition")
    print("  GET  /__stats          JSON counters")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping...")
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

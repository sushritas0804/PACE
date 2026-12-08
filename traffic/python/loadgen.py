#!/usr/bin/env python3
"""PACE synthetic traffic generator.

Replays an exam-portal workload against the sample application: a long quiet
period, a sharp registration-day spike, then a recovery tail.

Design notes
------------
* Standard library only. No pip install, no k6 required.
* The scenario JSON (traffic/scenarios/exam_portal.json) is the single source of
  truth for the traffic shape. The k6 script reads the same file, so the
  Python and k6 runs offer an identical workload.
* Open load model: a producer thread schedules requests at the target rate and
  a pool of worker threads executes them over persistent HTTP connections.
  When the pool cannot keep up, the achieved request rate drops - that
  saturation is real and is visible in the summary as achieved_rps < planned_rps.
* The run writes a machine-readable summary (JSON) plus a per-second timeline
  (CSV). Phase 3 (evaluation) consumes Prometheus metrics, but this summary is
  what proves the traffic shape itself was correct for a given run.

Usage
-----
    python traffic/python/loadgen.py --url http://127.0.0.1:8080
    python traffic/python/loadgen.py --url http://127.0.0.1:8080 --scale 6
    python traffic/python/loadgen.py --url http://127.0.0.1:8080 --dry-run
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import queue
import random
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

TOOL_NAME = "pace-loadgen"
TOOL_VERSION = "1.0.0"

HERE = os.path.dirname(os.path.abspath(__file__))
TRAFFIC_DIR = os.path.normpath(os.path.join(HERE, os.pardir))
DEFAULT_SCENARIO_PATH = os.path.normpath(os.path.join(TRAFFIC_DIR, "scenarios", "exam_portal.json"))
DEFAULT_RESULTS_DIR = os.path.normpath(os.path.join(TRAFFIC_DIR, "results"))

SCHEDULE_STEP_S = 0.05


# --------------------------------------------------------------------------- #
# Scenario model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Phase:
    """One phase of the traffic scenario."""

    name: str
    type: str
    duration_s: float
    target_rps: float
    from_rps: float = 0.0
    quiet: bool = False
    description: str = ""

    @property
    def start_rps(self) -> float:
        return self.from_rps if self.type == "linear_ramp" else self.target_rps

    @property
    def peak_rps(self) -> float:
        return max(self.start_rps, self.target_rps)

    @property
    def mean_rps(self) -> float:
        if self.type == "linear_ramp":
            return (self.start_rps + self.target_rps) / 2.0
        return self.target_rps


def load_scenario(path: str) -> Dict[str, Any]:
    """Load and sanity-check a scenario file."""
    with open(path, "r", encoding="utf-8") as handle:
        scenario = json.load(handle)
    if not scenario.get("phases"):
        raise ValueError("scenario file %s contains no phases" % path)
    if not scenario.get("endpoints"):
        raise ValueError("scenario file %s contains no endpoints" % path)
    for endpoint in scenario["endpoints"]:
        if endpoint.get("method") not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"):
            raise ValueError("unsupported method %r" % endpoint.get("method"))
        if not endpoint.get("path"):
            raise ValueError("endpoint %r has no path" % endpoint.get("role", "?"))
    return scenario


def build_phases(
    scenario: Dict[str, Any],
    scale: float = 1.0,
    quiet_scale: Optional[float] = None,
) -> List[Phase]:
    """Materialise the scenario phases, applying the duration scaling factors.

    ``scale`` multiplies every phase duration. ``quiet_scale`` multiplies only
    the phases flagged ``"quiet": true``, which is how a long quiet period is
    created without also stretching the spike.
    """
    if quiet_scale is None:
        quiet_scale = scale
    phases: List[Phase] = []
    for raw in scenario["phases"]:
        quiet = bool(raw.get("quiet", False))
        factor = quiet_scale if quiet else scale
        phases.append(
            Phase(
                name=str(raw["name"]),
                type=str(raw.get("type", "constant")),
                duration_s=float(raw.get("duration_s", 0.0)) * factor,
                target_rps=float(raw.get("target_rps", 0.0)),
                from_rps=float(raw.get("from_rps", 0.0)),
                quiet=quiet,
                description=str(raw.get("description", "")),
            )
        )
    return phases


def phase_rps_at(phase: Phase, t: float) -> float:
    """Instantaneous target request rate at time ``t`` seconds into the phase."""
    if t <= 0:
        return phase.start_rps
    if phase.type == "linear_ramp":
        if phase.duration_s <= 0:
            return phase.target_rps
        frac = min(t / phase.duration_s, 1.0)
        return phase.from_rps + (phase.target_rps - phase.from_rps) * frac
    return phase.target_rps


def phase_rps_integral(phase: Phase, t0: float, t1: float) -> float:
    """Exact demand (requests) generated by the phase between t0 and t1.

    The rate curve is linear inside a phase, so the trapezoid rule is exact
    and the scheduled request count matches the analytic integral.
    """
    step = t1 - t0
    if step <= 0:
        return 0.0
    if phase.type == "linear_ramp":
        return step * (phase_rps_at(phase, t0) + phase_rps_at(phase, t1)) / 2.0
    return step * phase_rps_at(phase, t0)


def schedule_phase(phase: Phase, step_s: float = SCHEDULE_STEP_S) -> List[float]:
    """Offsets (seconds from phase start) at which requests should be issued.

    The schedule is derived from the integral of the request-rate curve, so the
    Nth request is issued at the moment the accumulated demand reaches N. For a
    constant phase this gives an even 1/rps spacing; for a linear ramp it
    reproduces the ramp exactly (total requests = integral of the curve).
    """
    times: List[float] = []
    cumulative = 0.0
    next_request = 1.0
    t = 0.0
    while t < phase.duration_s - 1e-9:
        step = min(step_s, phase.duration_s - t)
        demand = phase_rps_integral(phase, t, t + step)
        next_cumulative = cumulative + demand
        while next_cumulative >= next_request - 1e-9:
            fraction = (next_request - cumulative) / demand if demand > 0 else 0.0
            times.append(t + fraction * step)
            next_request += 1.0
        cumulative = next_cumulative
        t += step
    return times


def vusers_for_phase(phase: Phase, vusers_per_rps: float) -> int:
    """Concurrency (pool size / k6 VUs) to use for a phase."""
    return max(1, int(round(phase.peak_rps * vusers_per_rps)))


def max_workers_for_phase(
    phase: Phase,
    vusers_per_rps: float,
    latency_budget_s: float,
    override: int = 0,
) -> int:
    """Upper bound for the worker pool of a phase.

    The pool must be able to cover ``target rate x latency`` concurrent
    requests, otherwise the client (not the server) becomes the bottleneck and
    the offered traffic shape is distorted. A 2x safety factor on the SLO
    latency budget is used, and never fewer than twice the baseline VUs.
    """
    if override and override > 0:
        return max(1, override)
    baseline = vusers_for_phase(phase, vusers_per_rps)
    needed = int(math.ceil(phase.peak_rps * latency_budget_s * 2.0))
    return max(4, 2 * baseline, needed)


# --------------------------------------------------------------------------- #
# Statistics helpers
# --------------------------------------------------------------------------- #
def percentile(values: Sequence[float], p: float) -> float:
    """Linear-interpolation percentile (same convention as numpy's default)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    k = (len(ordered) - 1) * (p / 100.0)
    lower = math.floor(k)
    upper = math.ceil(k)
    if lower == upper:
        return float(ordered[int(k)])
    return float(ordered[int(lower)] * (upper - k) + ordered[int(upper)] * (k - lower))


def latency_stats(values: Sequence[float]) -> Dict[str, float]:
    if not values:
        return {
            "count": 0,
            "mean_ms": 0.0,
            "p50_ms": 0.0,
            "p90_ms": 0.0,
            "p95_ms": 0.0,
            "p99_ms": 0.0,
            "max_ms": 0.0,
        }
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "mean_ms": round(sum(ordered) / len(ordered), 3),
        "p50_ms": round(percentile(ordered, 50), 3),
        "p90_ms": round(percentile(ordered, 90), 3),
        "p95_ms": round(percentile(ordered, 95), 3),
        "p99_ms": round(percentile(ordered, 99), 3),
        "max_ms": round(ordered[-1], 3),
    }


# --------------------------------------------------------------------------- #
# Request helpers
# --------------------------------------------------------------------------- #
def pick_endpoint(endpoints: Sequence[Dict[str, Any]], rng: random.Random) -> Dict[str, Any]:
    """Weighted random endpoint selection."""
    total = sum(float(e.get("weight", 1.0)) for e in endpoints)
    if total <= 0:
        return endpoints[0]
    threshold = rng.random() * total
    cumulative = 0.0
    for endpoint in endpoints:
        cumulative += float(endpoint.get("weight", 1.0))
        if threshold <= cumulative:
            return endpoint
    return endpoints[-1]


def render_body(body: Any, rng: random.Random) -> Optional[str]:
    """Render a request body, resolving the small set of template tokens."""
    if body is None:
        return None
    text = body if isinstance(body, str) else json.dumps(body)
    replacements = {
        "{{student_id}}": "1DI24AD%03d" % rng.randint(1, 999),
        "{{payload}}": "x" * rng.randint(8, 64),
        "{{email}}": "student%04d@example.edu" % rng.randint(1, 9999),
    }
    for token, value in replacements.items():
        text = text.replace(token, value)
    return text


def split_target(target: str) -> Tuple[str, str, int, str]:
    parts = urlsplit(target)
    scheme = parts.scheme or "http"
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if scheme == "https" else 80)
    prefix = parts.path.rstrip("/")
    return scheme, host, port, prefix


# --------------------------------------------------------------------------- #
# Run engine
# --------------------------------------------------------------------------- #
@dataclass
class Record:
    t_s: float
    phase_index: int
    latency_ms: float
    status: Optional[int]
    error: Optional[str]
    endpoint: str
    ok: bool
    start_s: float = 0.0


def _worker(
    worker_id: int,
    scheme: str,
    host: str,
    port: int,
    prefix: str,
    timeout: float,
    work: "queue.Queue",
    records: List[Record],
    lock: threading.Lock,
    run_start: float,
    stop_event: threading.Event,
    phase_stop: threading.Event,
    phase_index: int,
    pool: Dict[str, int],
    pool_lock: threading.Lock,
) -> None:
    connection = None
    connection_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    try:
        while True:
            try:
                item = work.get(timeout=0.1)
            except queue.Empty:
                if phase_stop.is_set() or stop_event.is_set():
                    break
                continue
            if item is None:
                break
            with pool_lock:
                pool["idle"] -= 1
            method, path, body = item
            payload = body.encode("utf-8") if body is not None else None
            headers = {
                "Host": host,
                "Accept": "*/*",
                "User-Agent": "%s/%s" % (TOOL_NAME, TOOL_VERSION),
                "Connection": "keep-alive",
            }
            if payload is not None:
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(payload))
            started = time.perf_counter()
            status: Optional[int] = None
            error: Optional[str] = None
            try:
                if connection is None:
                    connection = connection_cls(host, port, timeout=timeout)
                connection.request(method, prefix + path, body=payload, headers=headers)
                response = connection.getresponse()
                status = response.status
                response.read()
            except Exception as exc:  # noqa: BLE001 - any transport error is a failed request
                error = type(exc).__name__
                try:
                    if connection is not None:
                        connection.close()
                except Exception:  # noqa: BLE001
                    pass
                connection = None
            finished = time.perf_counter()
            record = Record(
                t_s=finished - run_start,
                phase_index=phase_index,
                latency_ms=(finished - started) * 1000.0,
                status=status,
                error=error,
                endpoint=path,
                ok=error is None and status is not None and status < 400,
                start_s=started - run_start,
            )
            with lock:
                records.append(record)
            with pool_lock:
                pool["idle"] += 1
    finally:
        try:
            if connection is not None:
                connection.close()
        except Exception:  # noqa: BLE001
            pass


def run_phase(
    phase: Phase,
    phase_index: int,
    target: str,
    endpoints: Sequence[Dict[str, Any]],
    rng: random.Random,
    timeout: float,
    vusers: int,
    max_workers: int,
    stop_event: threading.Event,
    records: List[Record],
    lock: threading.Lock,
    run_start: float,
) -> Dict[str, Any]:
    """Execute one phase of the scenario.

    The arrival rate is open (a schedule), not closed (a fixed worker count).
    The worker pool therefore grows on demand when the backlog builds up, up to
    ``max_workers``; otherwise a slow server would silently throttle the
    offered load and distort the traffic shape exactly when it matters.
    """
    scheme, host, port, prefix = split_target(target)
    schedule = schedule_phase(phase)
    work: "queue.Queue" = queue.Queue(maxsize=max(2, max_workers))
    pool = {"workers": 0, "idle": 0}
    pool_lock = threading.Lock()
    phase_stop = threading.Event()
    workers: List[threading.Thread] = []

    def spawn_worker() -> None:
        with pool_lock:
            pool["workers"] += 1
            pool["idle"] += 1
            worker_id = pool["workers"]
        thread = threading.Thread(
            target=_worker,
            args=(
                worker_id,
                scheme,
                host,
                port,
                prefix,
                timeout,
                work,
                records,
                lock,
                run_start,
                stop_event,
                phase_stop,
                phase_index,
                pool,
                pool_lock,
            ),
            daemon=True,
            name="loadgen-w%d" % worker_id,
        )
        workers.append(thread)
        thread.start()

    for _ in range(min(vusers, max_workers)):
        spawn_worker()

    phase_start = time.perf_counter()
    offered = 0
    dropped = 0
    try:
        for offset in schedule:
            if stop_event.is_set():
                break
            due = phase_start + offset
            delay = due - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            with pool_lock:
                backlog = work.qsize()
                idle = pool["idle"]
                worker_count = pool["workers"]
            if backlog > 0 and idle == 0 and worker_count < max_workers:
                spawn_worker()
            endpoint = pick_endpoint(endpoints, rng)
            body = render_body(endpoint.get("body"), rng)
            try:
                work.put((endpoint.get("method", "GET"), endpoint.get("path", "/"), body), timeout=5.0)
                offered += 1
            except queue.Full:
                dropped += 1
    finally:
        phase_stop.set()
        for worker in workers:
            worker.join(timeout=10.0)
        phase_end = time.perf_counter()
        records_phase = [r for r in records if r.phase_index == phase_index]
        # The achieved rate is the rate at which requests were ISSUED, measured
        # from the first to the last issue. That is what has to match the plan:
        # a slow server must not be mistaken for a slow client, and a client
        # that cannot keep up must show up as a shortfall.
        issue_times = sorted(r.start_s for r in records_phase)
        if len(issue_times) > 1:
            span = max(issue_times[-1] - issue_times[0], 1e-9)
        else:
            span = phase.duration_s if phase.duration_s > 0 else 1e-9
        achieved = len(records_phase) / span
        latencies = [r.latency_ms for r in records_phase]
        errors = sum(1 for r in records_phase if not r.ok)
        with pool_lock:
            peak_workers = pool["workers"]
        report = {
            "offered_requests": offered,
            "dropped_requests": dropped,
            "achieved_rps": round(achieved, 3),
            "achieved_rps_ratio": round(achieved / phase.mean_rps, 4) if phase.mean_rps else 0.0,
            "saturated": bool(phase.mean_rps and achieved < 0.95 * phase.mean_rps),
            "peak_workers": peak_workers,
            "requests": len(records_phase),
            "errors": errors,
            "p95_ms": round(percentile(latencies, 95), 3),
        }
        print(
            "[%6.1fs] phase %-22s planned_rps=%7.2f achieved_rps=%7.2f requests=%5d errors=%3d p95=%7.1fms"
            % (
                phase_end - run_start,
                phase.name,
                phase.mean_rps,
                achieved,
                len(records_phase),
                errors,
                percentile(latencies, 95),
            ),
            flush=True,
        )
    return report


def phase_report(
    phase: Phase,
    phase_index: int,
    records: Sequence[Record],
    threshold_ms: float,
    vusers_per_rps: float,
) -> Dict[str, Any]:
    """Aggregate one phase into a report block."""
    bucket = [r for r in records if r.phase_index == phase_index]
    latencies = [r.latency_ms for r in bucket]
    errors = sum(1 for r in bucket if not r.ok)
    duration = phase.duration_s
    return {
        "name": phase.name,
        "type": phase.type,
        "description": phase.description,
        "planned_duration_s": round(duration, 3),
        "planned_rps_mean": round(phase.mean_rps, 3),
        "planned_rps_peak": round(phase.peak_rps, 3),
        "vusers": vusers_for_phase(phase, vusers_per_rps),
        "achieved_rps": round(len(bucket) / duration, 3) if duration else 0.0,
        "requests": len(bucket),
        "errors": errors,
        "error_rate": round(errors / len(bucket), 5) if bucket else 0.0,
        "latency_ms": latency_stats(latencies),
        "slo": _slo_block(latencies, errors, len(bucket), threshold_ms, 0),
    }


def build_timeline(records: Sequence[Record], duration_s: float) -> List[Dict[str, Any]]:
    """Per-second request-rate / latency timeline."""
    buckets: Dict[int, List[Record]] = {}
    for record in records:
        buckets.setdefault(int(record.t_s), []).append(record)
    timeline: List[Dict[str, Any]] = []
    last_second = int(math.ceil(duration_s))
    for second in range(last_second):
        bucket = buckets.get(second, [])
        latencies = [r.latency_ms for r in bucket]
        errors = sum(1 for r in bucket if not r.ok)
        timeline.append(
            {
                "t_s": second,
                "requests": len(bucket),
                "errors": errors,
                "rps": len(bucket),
                "p50_ms": round(percentile(latencies, 50), 3),
                "p95_ms": round(percentile(latencies, 95), 3),
                "p99_ms": round(percentile(latencies, 99), 3),
                "max_ms": round(max(latencies), 3) if latencies else 0.0,
            }
        )
    return timeline


def _slo_block(
    latencies: Sequence[float],
    errors: int,
    total: int,
    threshold_ms: float,
    violating_windows_s: int,
) -> Dict[str, Any]:
    over = sum(1 for value in latencies if value > threshold_ms)
    return {
        "threshold_ms": threshold_ms,
        "requests_over_threshold": over,
        "violation_ratio": round(over / total, 5) if total else 0.0,
        "errors": errors,
        "error_ratio": round(errors / total, 5) if total else 0.0,
        "violating_windows_s": violating_windows_s,
    }


def run_scenario(
    scenario: Dict[str, Any],
    target: str,
    scale: float = 1.0,
    quiet_scale: Optional[float] = None,
    repeat: int = 1,
    only: Optional[Sequence[str]] = None,
    seed: Optional[int] = None,
    timeout: float = 5.0,
    quiet: bool = False,
    max_workers: int = 0,
    progress: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Run the scenario against ``target`` and return the run summary."""
    rng = random.Random(seed if seed is not None else random.randrange(2**31))
    phases = build_phases(scenario, scale=scale, quiet_scale=quiet_scale)
    if only:
        wanted = {name.strip() for name in only if name.strip()}
        phases = [phase for phase in phases if phase.name in wanted]
    if not phases:
        raise ValueError("no phases selected")

    endpoints = scenario["endpoints"]
    slo = scenario.get("slo", {})
    threshold_ms = float(slo.get("latency_ms", 200))
    latency_budget_s = threshold_ms / 1000.0
    vusers_per_rps = float(scenario.get("vusers_per_rps", 0.3))

    records: List[Record] = []
    lock = threading.Lock()
    stop_event = threading.Event()
    run_start = time.perf_counter()
    started_at = datetime.now(timezone.utc)

    phase_reports: List[Dict[str, Any]] = []
    phase_counter = 0
    for repeat_index in range(max(1, repeat)):
        for phase in phases:
            if stop_event.is_set():
                break
            if not quiet:
                print(
                    "[%6.1fs] >>> phase %-22s %s rps %.1f -> %.1f, %ds"
                    % (
                        time.perf_counter() - run_start,
                        phase.name,
                        phase.type,
                        phase.start_rps,
                        phase.target_rps,
                        phase.duration_s,
                    ),
                    flush=True,
                )
            if progress:
                progress("phase_start", {"phase": phase.name, "index": phase_counter})
            runtime = run_phase(
                phase=phase,
                phase_index=phase_counter,
                target=target,
                endpoints=endpoints,
                rng=rng,
                timeout=timeout,
                vusers=vusers_for_phase(phase, vusers_per_rps),
                max_workers=max_workers_for_phase(
                    phase, vusers_per_rps, latency_budget_s, max_workers
                ),
                stop_event=stop_event,
                records=records,
                lock=lock,
                run_start=run_start,
            )
            report = phase_report(phase, phase_counter, records, threshold_ms, vusers_per_rps)
            report.update(
                {
                    "offered_requests": runtime["offered_requests"],
                    "dropped_requests": runtime["dropped_requests"],
                    "achieved_rps": runtime["achieved_rps"],
                    "achieved_rps_ratio": runtime["achieved_rps_ratio"],
                    "saturated": runtime["saturated"],
                    "peak_workers": runtime["peak_workers"],
                }
            )
            phase_reports.append(report)
            if progress:
                progress("phase_end", {"phase": phase.name, "index": phase_counter})
            phase_counter += 1

    run_end = time.perf_counter()
    duration_s = run_end - run_start
    timeline = build_timeline(records, duration_s)
    violating_windows = sum(1 for bucket in timeline if bucket["p95_ms"] > threshold_ms)

    all_latencies = [r.latency_ms for r in records]
    total_errors = sum(1 for r in records if not r.ok)

    # Per-phase SLO violation windows (one second buckets inside each phase).
    cursor = 0.0
    for report in phase_reports:
        duration = float(report["planned_duration_s"])
        window_end = cursor + duration
        report["slo"]["violating_windows_s"] = sum(
            1
            for bucket in timeline
            if cursor <= bucket["t_s"] < window_end and bucket["p95_ms"] > threshold_ms
        )
        cursor = window_end

    warnings: List[str] = []
    for report in phase_reports:
        if report.get("saturated"):
            warnings.append(
                "phase '%s' was saturated: achieved %.2f rps of %.2f rps planned "
                "(the target could not be offered - raise --max-workers or lower the peak rate)"
                % (
                    report["name"],
                    report["achieved_rps"],
                    report["planned_rps_mean"],
                )
            )
        if report.get("dropped_requests"):
            warnings.append(
                "phase '%s' dropped %d scheduled requests (client-side backlog)"
                % (report["name"], report["dropped_requests"])
            )

    summary = {
        "meta": {
            "tool": TOOL_NAME,
            "tool_version": TOOL_VERSION,
            "scenario_name": scenario.get("name"),
            "scenario_version": scenario.get("version"),
            "target": target,
            "started_at": started_at.isoformat(timespec="seconds"),
            "ended_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "duration_s": round(duration_s, 3),
            "scale": scale,
            "quiet_scale": quiet_scale if quiet_scale is not None else scale,
            "repeat": repeat,
            "seed": seed,
            "timeout_s": timeout,
            "max_workers": max_workers,
            "slo": slo,
        },
        "phases": phase_reports,
        "totals": {
            "requests": len(records),
            "errors": total_errors,
            "error_rate": round(total_errors / len(records), 5) if records else 0.0,
            "throughput_rps": round(len(records) / duration_s, 3) if duration_s else 0.0,
            "latency_ms": latency_stats(all_latencies),
        },
        "slo": _slo_block(all_latencies, total_errors, len(records), threshold_ms, violating_windows),
        "warnings": warnings,
        "timeline": timeline,
    }
    return summary


# --------------------------------------------------------------------------- #
# Output helpers
# --------------------------------------------------------------------------- #
def write_summary(summary: Dict[str, Any], path: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(summary, handle, indent=2)
        handle.write("\n")


def write_timeline_csv(summary: Dict[str, Any], path: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write("t_s,requests,errors,rps,p50_ms,p95_ms,p99_ms,max_ms\n")
        for bucket in summary["timeline"]:
            handle.write(
                "%d,%d,%d,%d,%.3f,%.3f,%.3f,%.3f\n"
                % (
                    bucket["t_s"],
                    bucket["requests"],
                    bucket["errors"],
                    bucket["rps"],
                    bucket["p50_ms"],
                    bucket["p95_ms"],
                    bucket["p99_ms"],
                    bucket["max_ms"],
                )
            )


def print_summary(summary: Dict[str, Any]) -> None:
    totals = summary["totals"]
    slo = summary["slo"]
    print("")
    print("=" * 78)
    print("PACE traffic run summary")
    print("=" * 78)
    print("target            : %s" % summary["meta"]["target"])
    print("scenario          : %s (scale=%s, repeat=%s)" % (
        summary["meta"]["scenario_name"],
        summary["meta"]["scale"],
        summary["meta"]["repeat"],
    ))
    print("duration          : %.1f s" % summary["meta"]["duration_s"])
    print("requests          : %d (errors %d, %.3f%%)" % (
        totals["requests"],
        totals["errors"],
        totals["error_rate"] * 100.0,
    ))
    print("throughput        : %.2f rps" % totals["throughput_rps"])
    latency = totals["latency_ms"]
    print("latency ms        : p50=%.1f p90=%.1f p95=%.1f p99=%.1f max=%.1f" % (
        latency["p50_ms"], latency["p90_ms"], latency["p95_ms"], latency["p99_ms"], latency["max_ms"]
    ))
    print("SLO               : threshold=%.0fms over=%d ratio=%.3f%% violating_windows=%ds" % (
        slo["threshold_ms"],
        slo["requests_over_threshold"],
        slo["violation_ratio"] * 100.0,
        slo["violating_windows_s"],
    ))
    print("-" * 78)
    print("%-24s %10s %10s %8s %10s %10s" % ("phase", "plan rps", "got rps", "reqs", "p95 ms", "err %%"))
    for phase in summary["phases"]:
        print(
            "%-24s %10.2f %10.2f %8d %10.1f %10.3f"
            % (
                phase["name"],
                phase["planned_rps_mean"],
                phase["achieved_rps"],
                phase["requests"],
                phase["latency_ms"]["p95_ms"],
                phase["error_rate"] * 100.0,
            )
        )
    if summary.get("warnings"):
        print("-" * 78)
        for warning in summary["warnings"]:
            print("WARNING: %s" % warning)
    print("=" * 78)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PACE synthetic exam-portal traffic generator (standard library only).",
    )
    parser.add_argument("--scenario", default=DEFAULT_SCENARIO_PATH, help="scenario JSON file")
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="target base URL")
    parser.add_argument("--out", default=None, help="summary JSON path (default: traffic/results/run_<ts>.json)")
    parser.add_argument("--csv", default=None, help="timeline CSV path (default: alongside the summary)")
    parser.add_argument("--results-dir", default=DEFAULT_RESULTS_DIR, help="directory for default output paths")
    parser.add_argument("--scale", type=float, default=1.0, help="multiply every phase duration")
    parser.add_argument("--quiet-scale", type=float, default=None, help="multiply only the quiet phase durations")
    parser.add_argument("--repeat", type=int, default=1, help="repeat the whole scenario N times")
    parser.add_argument("--only", default=None, help="comma separated phase names to run")
    parser.add_argument("--seed", type=int, default=None, help="RNG seed for reproducible runs")
    parser.add_argument("--timeout", type=float, default=5.0, help="per request timeout in seconds")
    parser.add_argument(
        "--max-workers",
        type=int,
        default=0,
        help="maximum concurrent workers per phase (0 = size it from the scenario)",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the phase plan and exit")
    parser.add_argument("--quiet", action="store_true", help="suppress progress output")
    parser.add_argument("--version", action="version", version="%s %s" % (TOOL_NAME, TOOL_VERSION))
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        scenario = load_scenario(args.scenario)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print("error: cannot load scenario %s (%s)" % (args.scenario, exc), file=sys.stderr)
        return 2

    phases = build_phases(scenario, scale=args.scale, quiet_scale=args.quiet_scale)
    if args.only:
        wanted = {name.strip() for name in args.only.split(",") if name.strip()}
        phases = [phase for phase in phases if phase.name in wanted]

    if args.dry_run:
        print("Scenario: %s" % scenario.get("name"))
        print("Target  : %s" % args.url)
        print("Scale   : %s (quiet %s), repeat %s" % (args.scale, args.quiet_scale, args.repeat))
        print("%-24s %-14s %10s %10s %8s" % ("phase", "type", "from rps", "to rps", "seconds"))
        total = 0.0
        for phase in phases:
            total += phase.duration_s
            print(
                "%-24s %-14s %10.2f %10.2f %8.1f"
                % (phase.name, phase.type, phase.start_rps, phase.target_rps, phase.duration_s)
            )
        print("total planned duration: %.1f s" % total)
        return 0

    try:
        summary = run_scenario(
            scenario=scenario,
            target=args.url,
            scale=args.scale,
            quiet_scale=args.quiet_scale,
            repeat=args.repeat,
            only=[n.strip() for n in args.only.split(",")] if args.only else None,
            seed=args.seed,
            timeout=args.timeout,
            quiet=args.quiet,
            max_workers=args.max_workers,
        )
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = args.out or os.path.join(args.results_dir, "run_%s.json" % timestamp)
    csv_path = args.csv or out_path.replace(".json", "_timeline.csv")
    write_summary(summary, out_path)
    write_timeline_csv(summary, csv_path)
    if not args.quiet:
        print_summary(summary)
    print("summary written : %s" % out_path)
    print("timeline written: %s" % csv_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

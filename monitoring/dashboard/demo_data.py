"""Demo data for the PACE dashboard.

When Prometheus cannot be reached the dashboard still has to render something
useful, but it must never pretend that made-up numbers are a measurement.
So the dashboard falls back to the series generated here and marks every
response that contains them with ``"demo": true``; the UI then shows a
prominent "DEMO DATA" banner.

The shape of the generated series follows the exam-portal scenario
(``traffic/scenarios/exam_portal.json``): a long quiet phase, a ramp, a
registration spike and a recovery. The three strategies react differently:
the default HPA is late and over-provisions, the ML predictive one reacts
quickly, the cost-aware one reacts quickly but keeps fewer pods.

These numbers are **synthetic** - they are a demo of the dashboard, not a
measurement of the cluster.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Tuple

STRATEGIES = ["pace-hpa", "pace-ml", "pace-costaware"]

# quiet pods, pods during the spike, seconds into the spike when it reacts
SHAPES = {
    "pace-hpa": {"quiet": 2, "spike": 8, "react_at": 45},
    "pace-ml": {"quiet": 2, "spike": 7, "react_at": 5},
    "pace-costaware": {"quiet": 2, "spike": 4, "react_at": 5},
}
LATENCY_PEAK = {"pace-hpa": 260.0, "pace-ml": 210.0, "pace-costaware": 150.0}

SIGNAL_KINDS = {
    "pods": "pods",
    "cpu_cores": "cpu_cores",
    "memory_bytes": "memory_bytes",
    "request_rate": "request_rate",
    "latency_p95": "latency",
    "latency_avg": "latency_avg",
    "error_ratio": "error_ratio",
    "slo_violation": "slo_violation",
    "requests_total": "requests_total",
}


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


def _value(kind: str, strategy: str, load: float, cumulative: float) -> float:
    shape = SHAPES[strategy]
    peak = LATENCY_PEAK[strategy]
    if kind == "pods":
        if load < 0.2:
            return float(shape["quiet"])
        return float(shape["spike"])
    if kind == "cpu_cores":
        pods = shape["quiet"] if load < 0.2 else shape["spike"]
        return pods * (0.12 + 0.28 * load)
    if kind == "memory_bytes":
        pods = shape["quiet"] if load < 0.2 else shape["spike"]
        return pods * (95 * 1024 * 1024)
    if kind == "request_rate":
        return 5.0 + 145.0 * load
    if kind == "latency":
        return 35.0 + (peak - 35.0) * load
    if kind == "latency_avg":
        return 28.0 + (peak - 28.0) * load * 0.55
    if kind == "error_ratio":
        return 0.002 + 0.012 * max(0.0, load - 0.5) * 2.0
    if kind == "slo_violation":
        return 1.0 if (35.0 + (peak - 35.0) * load) > 200.0 else 0.0
    if kind == "requests_total":
        return cumulative
    return 0.0


def series(
    kind: str,
    strategy: str,
    start: float,
    end: float,
    step: float,
) -> List[Tuple[float, float]]:
    """One demo series: [(timestamp, value), ...]."""
    points: List[Tuple[float, float]] = []
    timestamp = start
    span = max(end - start, 1.0)
    cumulative = 0.0
    while timestamp <= end:
        load = _phase(timestamp, start, span)
        if kind == "request_rate":
            cumulative += load_rate(load) * step
        points.append((timestamp, _value(kind, strategy, load, cumulative)))
        timestamp += step
    return points


def load_rate(load: float) -> float:
    return 5.0 + 145.0 * load


def snapshot(window: str = "30m", now: float = None, step: float = 15.0) -> Dict[str, Any]:
    """Build a snapshot in the same shape ``prometheus.collect_snapshot`` returns."""
    from prometheus import window_bounds  # local import: keeps this module standalone

    start, end = window_bounds(window, now=now if now is not None else time.time())
    signals: Dict[str, Any] = {}
    for signal, kind in SIGNAL_KINDS.items():
        grouped: Dict[str, List[Tuple[float, float]]] = {}
        for strategy in STRATEGIES:
            grouped[strategy] = series(kind, strategy, start, end, step)
        signals[signal] = {"source": "demo", "query": None, "series": grouped, "attempts": []}
    return {
        "window": window,
        "start": start,
        "end": end,
        "step_s": step,
        "signals": signals,
        "demo": True,
    }

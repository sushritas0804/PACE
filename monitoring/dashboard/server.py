"""PACE dashboard - FastAPI application.

Serves the single page dashboard and a small JSON API on top of Prometheus and
the exported evaluation runs. It reuses the project's existing architecture
(FastAPI + Uvicorn, same as ``app/main.py``).

Run it:

    python -m uvicorn server:app --port 8088          (from monitoring/dashboard)
    python server.py --port 8088                      (equivalent)
    ./run_dashboard.ps1                               (Windows convenience)

API
---
GET /                  the dashboard page
GET /api/health        dashboard + Prometheus connectivity
GET /api/config        public configuration (strategies, SLO, cost model)
GET /api/summary?window=30m     headline numbers for the metric cards
GET /api/series?window=30m      time series for the charts
GET /api/evaluations             comparison table from the exported runs
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import demo_data as demo  # noqa: E402
import evaluations  # noqa: E402
import prometheus as prom  # noqa: E402

try:  # the dashboard runs on the project's stack: FastAPI + Uvicorn
    from fastapi import FastAPI
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    HAS_FASTAPI = True
except ImportError:  # pragma: no cover - depends on the environment
    FastAPI = None  # type: ignore[assignment]
    FileResponse = None  # type: ignore[assignment]
    StaticFiles = None  # type: ignore[assignment]
    HAS_FASTAPI = False

CONFIG_PATH = os.path.join(HERE, "config.json")
STATIC_DIR = os.path.join(HERE, "static")


def load_config() -> Dict[str, Any]:
    with open(CONFIG_PATH, "r", encoding="utf-8") as handle:
        config = json.load(handle)
    # The Prometheus URL can be overridden without touching the file, which is
    # what the tests and the demo machine use.
    override = os.environ.get("PACE_PROMETHEUS_URL")
    if override:
        config.setdefault("prometheus", {})["url"] = override
    return config


CONFIG = load_config()
RESULTS_DIR = os.path.normpath(os.path.join(HERE, CONFIG.get("results_dir", "../results")))


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _client() -> prom.PrometheusClient:
    prometheus_config = CONFIG.get("prometheus", {})
    return prom.PrometheusClient(
        prometheus_config.get("url", "http://localhost:9090"),
        timeout=float(prometheus_config.get("timeout_s", 10)),
    )


def _strategy_meta() -> Dict[str, Dict[str, Any]]:
    meta: Dict[str, Dict[str, Any]] = {}
    for entry in CONFIG.get("strategies", []):
        meta[entry["key"]] = {
            "label": entry.get("label", entry["key"]),
            "short": entry.get("short", entry["key"]),
            "color": entry.get("color", "#38bdf8"),
        }
    return meta


def _last(points: List[Any]) -> Optional[float]:
    return points[-1][1] if points else None


def _mean(points: List[Any]) -> Optional[float]:
    if not points:
        return None
    return sum(point[1] for point in points) / len(points)


def _max(points: List[Any]) -> Optional[float]:
    if not points:
        return None
    return max(point[1] for point in points)


def _sum(points: List[Any]) -> Optional[float]:
    if not points:
        return None
    return sum(point[1] for point in points)


def _strategy_names(snapshot: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    for entry in snapshot.get("signals", {}).values():
        for strategy in entry.get("series", {}):
            if strategy not in names:
                names.append(strategy)
    return names


def _build_summary(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Turn the raw snapshot into the numbers the metric cards show."""
    signals = snapshot.get("signals", {})
    meta = _strategy_meta()
    resources = CONFIG.get("resources", {})
    cpu_limit = float(resources.get("container_cpu_limit_cores", 0.5)) or 1.0
    memory_limit = float(resources.get("container_memory_limit_bytes", 536870912)) or 1.0
    cost_config = CONFIG.get("cost", {})
    cost_per_pod_hour = float(cost_config.get("cost_per_pod_hour", 0.10))

    evaluation_rows = {
        row.get("strategy"): row
        for row in evaluations.live_evaluation(snapshot, CONFIG)
    }

    strategies: Dict[str, Any] = {}
    for strategy in _strategy_names(snapshot):
        pods = signals.get("pods", {}).get("series", {}).get(strategy, [])
        cpu = signals.get("cpu_cores", {}).get("series", {}).get(strategy, [])
        memory = signals.get("memory_bytes", {}).get("series", {}).get(strategy, [])
        rate = signals.get("request_rate", {}).get("series", {}).get(strategy, [])
        latency = signals.get("latency_p95", {}).get("series", {}).get(strategy, [])
        latency_avg = signals.get("latency_avg", {}).get("series", {}).get(strategy, [])
        requests_total = signals.get("requests_total", {}).get("series", {}).get(strategy, [])
        errors = signals.get("error_ratio", {}).get("series", {}).get(strategy, [])
        violation = signals.get("slo_violation", {}).get("series", {}).get(strategy, [])

        pod_current = _last(pods)
        pod_mean = _mean(pods)
        cpu_per_pod = (_sum(cpu) / len(pods)) if (cpu and pods and pod_mean) else None
        memory_per_pod = (_sum(memory) / len(pods)) if (memory and pods and pod_mean) else None
        violation_ratio = (
            (sum(1 for _, value in violation if value >= 1) / len(violation)) if violation else None
        )
        row = evaluation_rows.get(strategy, {})

        strategies[strategy] = {
            "strategy": strategy,
            "label": meta.get(strategy, {}).get("label", strategy),
            "short": meta.get(strategy, {}).get("short", strategy),
            "color": meta.get(strategy, {}).get("color", "#38bdf8"),
            "pods": {"current": pod_current, "mean": pod_mean, "max": _max(pods)},
            "cpu": {
                "cores_total": _last(cpu),
                "cores_per_pod": cpu_per_pod,
                "utilisation_pct": (cpu_per_pod / cpu_limit * 100.0) if cpu_per_pod is not None else None,
                "limit_cores": cpu_limit,
            },
            "memory": {
                "bytes_total": _last(memory),
                "bytes_per_pod": memory_per_pod,
                "utilisation_pct": (memory_per_pod / memory_limit * 100.0) if memory_per_pod is not None else None,
                "limit_bytes": memory_limit,
            },
            "request_rate": {
                "current": _last(rate),
                "mean": _mean(rate),
                "peak": _max(rate),
            },
            "requests_total": {
                "current": _last(requests_total),
                "increase": _sum(rate) * float(snapshot.get("step_s", 15)) if rate else None,
            },
            "latency": {
                "p95_current_ms": _last(latency),
                "p95_mean_ms": _mean(latency),
                "p95_max_ms": _max(latency),
                "avg_current_ms": _last(latency_avg),
                "avg_mean_ms": _mean(latency_avg),
            },
            "error_ratio": {"current": _last(errors), "mean": _mean(errors)},
            "slo": {
                "violation_ratio": violation_ratio,
                "violation_seconds": row.get("slo_violation_seconds"),
                "pod_hours": row.get("pod_hours"),
            },
            "cost": {
                "per_hour": (pod_mean * cost_per_pod_hour) if pod_mean is not None else None,
                "total": row.get("estimated_cost"),
                "cost_per_pod_hour": cost_per_pod_hour,
            },
            "scaling_lag_seconds": row.get("scaling_lag_seconds"),
        }

    totals = {
        "pods": sum((s["pods"]["current"] or 0) for s in strategies.values()),
        "cpu_utilisation_pct": _weighted_mean(
            [(s["cpu"]["utilisation_pct"], s["pods"]["current"] or 0) for s in strategies.values()]
        ),
        "memory_utilisation_pct": _weighted_mean(
            [(s["memory"]["utilisation_pct"], s["pods"]["current"] or 0) for s in strategies.values()]
        ),
        "request_rate": sum((s["request_rate"]["current"] or 0) for s in strategies.values()),
        "requests_total": sum((s["requests_total"]["current"] or 0) for s in strategies.values()),
        "latency_avg_ms": _weighted_mean(
            [(s["latency"]["avg_current_ms"], s["request_rate"]["current"] or 0) for s in strategies.values()]
        ),
        "latency_p95_max_ms": max(
            [s["latency"]["p95_current_ms"] or 0 for s in strategies.values()] or [0]
        ),
        "cost_per_hour": sum((s["cost"]["per_hour"] or 0) for s in strategies.values()),
        "pod_hours": sum((s["slo"]["pod_hours"] or 0) for s in strategies.values()),
        "slo_violation_seconds": sum((s["slo"]["violation_seconds"] or 0) for s in strategies.values()),
    }
    window_seconds = max(snapshot.get("end", 0) - snapshot.get("start", 0), 1)
    totals["slo_violation_ratio"] = totals["slo_violation_seconds"] / window_seconds
    return {"strategies": strategies, "totals": totals}


def _weighted_mean(pairs: List[Any]) -> Optional[float]:
    usable = [(value, weight) for value, weight in pairs if value is not None and weight]
    if not usable:
        return None
    total_weight = sum(weight for _, weight in usable)
    return sum(value * weight for value, weight in usable) / total_weight


# --------------------------------------------------------------------------- #
# Handlers
#
# They are plain functions returning plain data, so they can be called
# directly (tests, the local preview harness) and registered on FastAPI
# without a second implementation.
# --------------------------------------------------------------------------- #
def index() -> Any:
    """The dashboard page."""
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


def api_health() -> Dict[str, Any]:
    available, message = _client().ping()
    return {
        "dashboard": "ok",
        "prometheus": {
            "url": CONFIG.get("prometheus", {}).get("url"),
            "available": available,
            "message": message,
        },
        "demo_mode": not available,
        "results_dir": RESULTS_DIR,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def api_config() -> Dict[str, Any]:
    return {
        "title": CONFIG.get("title"),
        "subtitle": CONFIG.get("subtitle"),
        "strategies": CONFIG.get("strategies", []),
        "slo": CONFIG.get("slo", {}),
        "cost": CONFIG.get("cost", {}),
        "resources": CONFIG.get("resources", {}),
        "windows": CONFIG.get("windows", []),
        "default_window": CONFIG.get("default_window", "30m"),
        "refresh_seconds": CONFIG.get("refresh_seconds", 15),
        "prometheus_url": CONFIG.get("prometheus", {}).get("url"),
    }


def api_summary(window: str = "30m") -> Dict[str, Any]:
    client = _client()
    available, message = client.ping()
    if not available:
        # Prometheus is down: fall back to the clearly labelled demo data so
        # the dashboard still renders, and say so in the response.
        snapshot = demo.snapshot(window=window)
        summary = _build_summary(snapshot)
        summary.update(
            {
                "available": True,
                "demo": True,
                "error": message,
                "prometheus_url": CONFIG.get("prometheus", {}).get("url"),
                "window": window,
                "window_start": snapshot["start"],
                "window_end": snapshot["end"],
                "sources": {name: "demo" for name in snapshot.get("signals", {})},
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
        return summary
    snapshot = prom.collect_snapshot(client, CONFIG, window=window)
    summary = _build_summary(snapshot)
    summary.update(
        {
            "available": True,
            "demo": False,
            "error": None,
            "prometheus_url": CONFIG.get("prometheus", {}).get("url"),
            "window": window,
            "window_start": snapshot["start"],
            "window_end": snapshot["end"],
            "sources": {
                name: entry.get("source") for name, entry in snapshot.get("signals", {}).items()
            },
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )
    return summary


def api_series(window: str = "30m") -> Dict[str, Any]:
    client = _client()
    available, message = client.ping()
    if not available:
        snapshot = demo.snapshot(window=window)
        return _series_payload(snapshot, window, demo_data=True, error=message)
    snapshot = prom.collect_snapshot(client, CONFIG, window=window)
    return _series_payload(snapshot, window, demo_data=False, error=None)


def _series_payload(
    snapshot: Dict[str, Any],
    window: str,
    demo_data: bool,
    error: Optional[str],
) -> Dict[str, Any]:
    signals: Dict[str, Any] = {}
    sources: Dict[str, Any] = {}
    for name, entry in snapshot.get("signals", {}).items():
        signals[name] = {
            strategy: [[timestamp, value] for timestamp, value in points]
            for strategy, points in entry.get("series", {}).items()
        }
        sources[name] = entry.get("source")
    return {
        "available": True,
        "demo": demo_data,
        "error": error,
        "window": window,
        "start": snapshot.get("start", 0),
        "end": snapshot.get("end", 0),
        "step_s": snapshot.get("step_s", 15),
        "signals": signals,
        "sources": sources,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def api_evaluations() -> Dict[str, Any]:
    runs = evaluations.load_runs(RESULTS_DIR)
    table = evaluations.comparison_table(runs)
    table["results_dir"] = RESULTS_DIR
    table["live"] = evaluations.summarise_for_ui(evaluations.live_evaluation({"signals": {}}, CONFIG))
    return table


def api_evaluations_live(window: str = "30m") -> Dict[str, Any]:
    """Evaluation numbers for the window that is currently on screen."""
    client = _client()
    available, message = client.ping()
    if not available:
        snapshot = demo.snapshot(window=window)
        results = evaluations.live_evaluation(snapshot, CONFIG)
        return {
            "available": True,
            "demo": True,
            "error": message,
            "window": window,
            "results": evaluations.summarise_for_ui(results),
        }
    snapshot = prom.collect_snapshot(client, CONFIG, window=window)
    results = evaluations.live_evaluation(snapshot, CONFIG)
    return {
        "available": True,
        "demo": False,
        "error": None,
        "window": window,
        "results": evaluations.summarise_for_ui(results),
    }


# --------------------------------------------------------------------------- #
# Application
# --------------------------------------------------------------------------- #
def create_app():
    """Build the FastAPI application (the project's existing stack)."""
    if not HAS_FASTAPI:
        raise RuntimeError(
            "fastapi and uvicorn are required to serve the dashboard. "
            "Install them with: pip install -r requirements.txt"
        )
    application = FastAPI(title="PACE Control Room", version="1.0.0")
    if os.path.isdir(STATIC_DIR):
        application.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    application.get("/", include_in_schema=False)(index)
    application.get("/api/health")(api_health)
    application.get("/api/config")(api_config)
    application.get("/api/summary")(api_summary)
    application.get("/api/series")(api_series)
    application.get("/api/evaluations")(api_evaluations)
    application.get("/api/evaluations/live")(api_evaluations_live)
    return application


app = create_app() if HAS_FASTAPI else None


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the PACE dashboard.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    if not HAS_FASTAPI:
        print("fastapi and uvicorn are not installed in this interpreter.")
        print("Install them with:  pip install -r requirements.txt")
        return 2

    import uvicorn

    print("PACE dashboard -> http://%s:%d" % (args.host, args.port))
    print("Prometheus     -> %s" % CONFIG.get("prometheus", {}).get("url"))
    uvicorn.run(app, host=args.host, port=args.port, reload=args.reload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

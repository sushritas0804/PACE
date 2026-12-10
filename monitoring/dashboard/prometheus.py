"""Prometheus access for the PACE dashboard.

Standard library only (urllib), so the dashboard does not add a dependency to
the project. The client speaks the real Prometheus HTTP API:

    GET /api/v1/query_range?query=...&start=...&end=...&step=...
    GET /api/v1/query?query=...

Every signal is asked for twice: first through the recording rule from
``monitoring/prometheus/rules/pace-recording-rules.yml`` and, when that returns
nothing, through the raw fallback query. That way the dashboard still works
against a Prometheus that does not have the rules loaded yet.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

Series = Dict[str, Any]


class PrometheusError(RuntimeError):
    """Raised when Prometheus cannot be reached or answers with an error."""


class PrometheusClient:
    """Minimal Prometheus HTTP API client."""

    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.timeout = timeout

    # -- plumbing ---------------------------------------------------------- #
    def _get(self, path: str, params: Dict[str, str]) -> Dict[str, Any]:
        url = "%s%s?%s" % (self.base_url, path, urlencode(params))
        request = Request(url, headers={"Accept": "application/json"})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8")[:200]
            except Exception:  # noqa: BLE001
                pass
            raise PrometheusError("HTTP %s from Prometheus%s" % (exc.code, (": " + detail) if detail else ""))
        except URLError as exc:
            raise PrometheusError("cannot reach Prometheus at %s (%s)" % (self.base_url, exc.reason))
        except (TimeoutError, OSError) as exc:
            raise PrometheusError("cannot reach Prometheus at %s (%s)" % (self.base_url, exc))
        if payload.get("status") != "success":
            raise PrometheusError("prometheus error: %s" % payload.get("error", payload))
        return payload

    # -- public API -------------------------------------------------------- #
    def query(self, expr: str, timestamp: Optional[float] = None) -> List[Series]:
        params = {"query": expr}
        if timestamp is not None:
            params["time"] = "%.3f" % timestamp
        payload = self._get("/api/v1/query", params)
        return _to_series(payload)

    def query_range(self, expr: str, start: float, end: float, step: float) -> List[Series]:
        payload = self._get(
            "/api/v1/query_range",
            {
                "query": expr,
                "start": "%.3f" % start,
                "end": "%.3f" % end,
                "step": "%.3f" % step,
            },
        )
        return _to_series(payload)

    def ping(self) -> Tuple[bool, str]:
        """Return (available, message) without raising."""
        try:
            self._get("/api/v1/query", {"query": "vector(1)"})
            return True, "connected"
        except PrometheusError as exc:
            return False, str(exc)


def _to_series(payload: Dict[str, Any]) -> List[Series]:
    """Convert a Prometheus response into [{labels, points}]."""
    result: List[Series] = []
    for item in payload.get("data", {}).get("result", []):
        labels = dict(item.get("metric", {}) or {})
        points: List[Tuple[float, float]] = []
        for timestamp, value in item.get("values", []) or []:
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number != number:  # NaN
                continue
            points.append((float(timestamp), number))
        points.sort()
        result.append({"labels": labels, "points": points})
    return result


def strategy_of(series: Series) -> str:
    """The strategy a series belongs to."""
    labels = series.get("labels", {}) or {}
    for key in ("strategy", "app", "deployment"):
        value = labels.get(key)
        if value:
            return str(value)
    return "unknown"


def group_by_strategy(series_list: Sequence[Series]) -> Dict[str, List[Tuple[float, float]]]:
    """{strategy: [(timestamp, value)]} for a list of Prometheus series."""
    grouped: Dict[str, List[Tuple[float, float]]] = {}
    for series in series_list:
        grouped.setdefault(strategy_of(series), []).extend(series.get("points", []))
    for points in grouped.values():
        points.sort()
    return grouped


def window_bounds(window: str, now: Optional[float] = None) -> Tuple[float, float]:
    """Convert '30m' / '3h' / '24h' into (start, end) unix timestamps."""
    end = now if now is not None else time.time()
    text = (window or "30m").strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    multiplier = 1.0
    if text and text[-1] in units:
        multiplier = float(units[text[-1]])
        text = text[:-1]
    try:
        amount = float(text)
    except ValueError:
        # an unknown window means the default window (30 minutes)
        amount = 30.0
        multiplier = 60.0
    if amount <= 0:
        amount = 30.0
        multiplier = 60.0
    return end - amount * multiplier, end


def collect_signal(
    client: PrometheusClient,
    signal: Dict[str, Any],
    start: float,
    end: float,
    step: float,
) -> Dict[str, Any]:
    """Query one signal, preferring the recording rule and falling back."""
    attempts: List[Dict[str, str]] = []
    queries: List[Tuple[str, str]] = []
    if signal.get("recording_rule"):
        queries.append(("recording_rule", signal["recording_rule"]))
    if signal.get("fallback"):
        queries.append(("fallback", signal["fallback"]))
    for source, expr in queries:
        try:
            series_list = client.query_range(expr, start, end, step)
        except PrometheusError as exc:
            attempts.append({"source": source, "status": "error", "detail": str(exc)})
            continue
        grouped = group_by_strategy(series_list)
        if grouped:
            attempts.append({"source": source, "status": "ok"})
            return {
                "source": source,
                "query": expr,
                "series": grouped,
                "attempts": attempts,
            }
        attempts.append({"source": source, "status": "empty"})
    return {"source": None, "query": queries[0][1] if queries else None, "series": {}, "attempts": attempts}


def collect_snapshot(
    client: PrometheusClient,
    config: Dict[str, Any],
    window: str = "30m",
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Collect every configured signal for the requested window."""
    prometheus_config = config.get("prometheus", {})
    step = float(prometheus_config.get("step_s", 15))
    start, end = window_bounds(window, now=now)
    signals: Dict[str, Any] = {}
    for name, signal in config.get("queries", {}).items():
        signals[name] = collect_signal(client, signal, start, end, step)
    return {
        "window": window,
        "start": start,
        "end": end,
        "step_s": step,
        "signals": signals,
    }

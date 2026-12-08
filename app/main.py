"""PACE demo app - exam portal.

Two authors' worth of surface:
  - Bindhu's exam-portal routes (/exams, /exams/{id}, /health)
  - Thanishka's traffic contract (/api/questions, /api/login, POST /api/register)
  - Demo instrumentation: Prometheus metrics in the pace_app_* namespace,
    a `strategy` label fed from the PACE_STRATEGY env var so monitoring can
    group by scaling strategy (Run A = pace-hpa, Run B = pace-costaware).

Routes:
  GET  /                homepage (HTML, light work)
  GET  /exams           exam listing
  GET  /exams/{id}      exam detail
  GET  /api/questions   question catalogue (light)
  POST /api/register    registration submit - burns ~50ms CPU (self-calibrating)
  POST /api/login       demo login (light)
  GET  /api/register    same burn via GET (convenience for curl/demos)
  GET  /health          health JSON
  GET  /healthz         k8s probe
  GET  /metrics         Prometheus metrics

The self-calibrating CPU burn keeps "one pod ~= 20 req/s" true on any CPU,
which is what the cost model and the HPA demo depend on.
"""
import hashlib
import os
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

WORK_SECONDS = 0.05  # CPU seconds per registration (~20 rps per pod at full tilt)
STRATEGY = os.environ.get("PACE_STRATEGY", "unknown")  # demo label for Run A/B grouping

REQS = Counter("pace_app_http_requests_total", "Exam portal requests",
               ["route", "status", "strategy"])
LAT = Histogram("pace_app_http_request_duration_seconds", "Request latency (s)",
                ["route", "status", "strategy"],
                buckets=(0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 20))
INFLIGHT = Gauge("pace_app_requests_inflight", "Requests being served right now")


def _record(route: str, status: str, seconds: float) -> None:
    REQS.labels(route=route, status=status, strategy=STRATEGY).inc()
    LAT.labels(route=route, status=status, strategy=STRATEGY).observe(seconds)


app = FastAPI(title="PACE Exam Portal")

exams = [
    {"id": 1, "name": "Python Programming"},
    {"id": 2, "name": "Kubernetes"},
    {"id": 3, "name": "Cloud Computing"},
]

questions = [
    {"id": 1, "exam": "Python Programming", "text": "What does GIL stand for?"},
    {"id": 2, "exam": "Kubernetes", "text": "Name the component that schedules pods."},
    {"id": 3, "exam": "Cloud Computing", "text": "IaaS vs PaaS - one line each."},
]

PAGE = """<html><head><title>PACE Exam Portal</title></head>
<body style="font-family:sans-serif;text-align:center;margin-top:80px">
  <h1>&#127891; Aditya University &mdash; Exam Portal</h1>
  <p>Registration, hall tickets, results. <b>PACE demo deployment.</b></p>
  <p>Hit <code>/api/register</code> to simulate a registration submit.</p>
</body></html>"""


def burn_cpu(seconds: float) -> str:
    """Determinate CPU work - loop until the CPU budget is spent."""
    deadline = time.perf_counter() + seconds
    blob = b"pace-exam-portal-2026"
    while time.perf_counter() < deadline:
        blob = hashlib.sha256(blob).digest()
    return blob.hex()[:12]


@app.get("/", response_class=HTMLResponse)
def home():
    INFLIGHT.inc()
    start = time.perf_counter()
    try:
        time.sleep(0.02)  # light page: DB-ish wait, not CPU
        return HTMLResponse(PAGE)
    finally:
        _record("home", "200", time.perf_counter() - start)
        INFLIGHT.dec()


@app.get("/exams")
def get_exams():
    start = time.perf_counter()
    _record("exams", "200", time.perf_counter() - start)
    return {"exams": exams}


@app.get("/exams/{exam_id}")
def get_exam(exam_id: int):
    start = time.perf_counter()
    found = next((e for e in exams if e["id"] == exam_id), None)
    if found is None:
        _record("exams", "404", time.perf_counter() - start)
        raise HTTPException(status_code=404, detail="Exam not found")
    _record("exams", "200", time.perf_counter() - start)
    return found


@app.get("/api/questions")
def get_questions():
    start = time.perf_counter()
    time.sleep(0.01)  # catalogue lookup wait
    _record("questions", "200", time.perf_counter() - start)
    return {"questions": questions}


def _register_cpu():
    INFLIGHT.inc()
    start = time.perf_counter()
    try:
        tx = burn_cpu(WORK_SECONDS)
        _record("register", "200", time.perf_counter() - start)
        return {"status": "accepted", "tx": tx}
    finally:
        INFLIGHT.dec()


@app.post("/api/register")
def register_post():
    return _register_cpu()


@app.get("/api/register")
def register_get():
    return _register_cpu()


@app.post("/api/login")
def login():
    start = time.perf_counter()
    time.sleep(0.01)
    _record("login", "200", time.perf_counter() - start)
    return {"status": "logged_in", "mode": "demo"}


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/metrics")
def metrics():
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

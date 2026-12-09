"""PACE demo app — exam portal.

Combined app: Bindhu's exam-portal routes + Sushrita's demo instrumentation.

Routes:
  GET /                homepage (HTML, light work)
  GET /exams           Bindhu's exam listing
  GET /exams/{id}      Bindhu's exam detail
  GET /api/register    registration submit - burns ~50ms of CPU (self-calibrating)
  GET /health          simple health JSON  (Bindhu's)
  GET /healthz         k8s probe endpoint  (works with k8s/*.yaml probes)
  GET /metrics         Prometheus metrics

The self-calibrating CPU burn keeps "one pod ~= 20 req/s" true on any CPU,
which is what the cost model and the HPA demo depend on.
"""
import hashlib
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

REQS = Counter("pace_requests_total", "Exam portal requests", ["route"])
LAT = Histogram(
    "pace_request_latency_seconds",
    "Request latency (s)",
    ["route"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20),
)
INFLIGHT = Gauge("pace_requests_inflight", "Requests being served right now")

app = FastAPI(title="PACE Exam Portal")

exams = [
    {"id": 1, "name": "Python Programming"},
    {"id": 2, "name": "Kubernetes"},
    {"id": 3, "name": "Cloud Computing"},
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
        LAT.labels(route="home").observe(time.perf_counter() - start)
        REQS.labels(route="home").inc()
        INFLIGHT.dec()


@app.get("/exams")
@app.get("/api/questions")
def get_exams():
    REQS.labels(route="exams").inc()
    return {"exams": exams}


@app.get("/exams/{exam_id}")
def get_exam(exam_id: int):
    REQS.labels(route="exams").inc()
    for exam in exams:
        if exam["id"] == exam_id:
            return exam
    raise HTTPException(status_code=404, detail="Exam not found")


@app.get("/api/register")
@app.post("/api/register")
def register():
    INFLIGHT.inc()
    start = time.perf_counter()
    try:
        tx = burn_cpu(WORK_SECONDS)
        return {"status": "accepted", "tx": tx}
    finally:
        LAT.labels(route="register").observe(time.perf_counter() - start)
        REQS.labels(route="register").inc()
        INFLIGHT.dec()


@app.post("/api/login")
def login():
    return {"status": "ok", "token": "demo-token"}


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/metrics")
def metrics():
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

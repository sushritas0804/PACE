"""Synthetic exam-portal traffic generator for the PACE demo.

Pattern (why exam portals): long quiet periods punctured by sharp spikes —
registration deadlines and result days. Default profile:

    quiet (40% of run) -> ramp up (~30s) -> spike plateau (25%) -> instant drop -> quiet

Writes one CSV per run to traffic/results/ with target rps, served rps,
latency mean/p95 (the SLO story lives in that file), and error count.

Examples:
    python generate_traffic.py --host http://127.0.0.1:30080 --duration 600
    python generate_traffic.py --pattern flat --duration 120      # constant 20 rps sanity run
"""
import argparse
import concurrent.futures as cf
import csv
import os
import random
import statistics
import sys
import threading
import time
from datetime import datetime
from urllib.parse import urlparse

import requests

URLS = ["/", "/api/register", "/api/register"]  # 1 light : 2 heavy - like a real portal


def exam_rps(t: float, dur: float, base: float, spike: float) -> float:
    """Exam-portal curve at time t (s) of a dur-second run."""
    quiet_end = 0.40 * dur
    ramp = min(30.0, 0.05 * dur)
    hold_end = quiet_end + ramp + 0.25 * dur
    if t < quiet_end:
        rps = base
    elif t < quiet_end + ramp:
        rps = base + (spike - base) * ((t - quiet_end) / ramp)
    elif t < hold_end:
        rps = spike
    else:
        rps = base
    return rps * random.uniform(0.9, 1.1)  # organic jitter


def flat_rps(t: float, dur: float, base: float, spike: float) -> float:
    return base


PATTERNS = {"exam": exam_rps, "flat": flat_rps}


def worker(url: str, results: list, lock: threading.Lock):
    t0 = time.perf_counter()
    ok, code = False, 0
    try:
        r = requests.get(url, timeout=15)
        ok, code = r.ok, r.status_code
    except requests.RequestException:
        code = -1
    with lock:
        results.append((time.perf_counter() - t0, ok, code))


def main():
    ap = argparse.ArgumentParser(description="PACE exam-portal load generator")
    ap.add_argument("--host", default="http://127.0.0.1:30080")
    ap.add_argument("--duration", type=int, default=600, help="seconds")
    ap.add_argument("--base-rps", type=float, default=5.0)
    ap.add_argument("--spike-rps", type=float, default=60.0)
    ap.add_argument("--pattern", choices=PATTERNS, default="exam")
    ap.add_argument("--tag", default="run", help="csv filename tag")
    args = ap.parse_args()

    base = urlparse(args.host)
    urls = [f"{base.scheme}://{base.netloc}{p}" for p in URLS]
    pattern = PATTERNS[args.pattern]

    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{args.tag}_{datetime.now():%H%M%S}.csv")

    pool = cf.ThreadPoolExecutor(max_workers=128)
    lock = threading.Lock()
    print(f"-> {args.host} | pattern={args.pattern} {args.base_rps}->{args.spike_rps} rps "
          f"| {args.duration}s | csv: {out_path}")

    t_start = time.perf_counter()
    with open(out_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["t_sec", "target_rps", "served", "err", "lat_mean_s", "lat_p95_s"])
        while (t := time.perf_counter() - t_start) < args.duration:
            tick = min(1.0, args.duration - t)
            n = int(round(pattern(t, args.duration, args.base_rps, args.spike_rps) * tick))
            results = []
            for _ in range(n):
                pool.submit(worker, random.choice(urls), results, lock)
            # let this tick's requests land before logging the second
            deadline = t_start + t + tick
            while time.perf_counter() < deadline:
                time.sleep(0.02)
            lat = sorted(r[0] for r in results)
            p95 = lat[int(0.95 * len(lat))] if lat else 0
            w.writerow([f"{t:.0f}", n / tick if tick else 0,
                        sum(1 for r in results if r[1]),
                        sum(1 for r in results if not r[1]),
                        f"{statistics.mean(lat):.3f}" if lat else 0,
                        f"{p95:.3f}"])
            print(f"\r  t={t:4.0f}s target={n:3d} reqs ok={sum(1 for r in results if r[1]):3d}"
                  f" lat_avg={statistics.mean(lat):5.2f}s" if lat else "", end="")

    fh.close()
    pool.shutdown(wait=True)
    print("\n[done] csv:", out_path)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)

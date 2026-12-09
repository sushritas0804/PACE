"""PACE scaler loop — the closed demo loop (2-day plan, Tue 14:00-18:00).

Every CYCLE seconds:
  1. scrape the app's /metrics for live rps (delta of requests_total counter)
  2. attach it to history and project the next window (forecaster.max_next_window)
  3. decision layer picks N pods (cost-aware or predictive-only)
  4. kubectl scale (unless --dry-run)
  5. append decision to ml/data/decisions.csv — the explainability exhibit

Run A (baseline reactive HPA) simply runs with --strategy off.
"""
import argparse
import csv
import os
import re
import subprocess
import time
from datetime import datetime

import pandas as pd
import requests

from decision import DECIDERS, CostModel

DEPLOYMENT = "pace-exam-portal"


def current_pods() -> int:
    out = subprocess.run(
        ["kubectl", "get", "deployment", DEPLOYMENT, "-o",
         "jsonpath={.spec.replicas}"], capture_output=True, text=True, check=True)
    return int(out.stdout)


def set_pods(n: int) -> None:
    subprocess.run(["kubectl", "scale", f"deployment/{DEPLOYMENT}",
                    f"--replicas={n}"], check=True, capture_output=True)


def live_rps(base_url: str, window_s: float, sample_every: float = 2.0) -> float:
    """Requests/sec measured from the app's own prometheus counter."""
    pat = re.compile(r"pace_app_http_requests_total\{[^}]*route=\"register\"[^}]*\}\s+([0-9.e+]+)")
    def count():
        txt = requests.get(f"{base_url}/metrics", timeout=10).text
        vals = [float(m) for m in pat.findall(txt)]
        return sum(vals) if vals else 0.0
    c0, t0 = count(), time.perf_counter()
    time.sleep(window_s)
    c1, t1 = count(), time.perf_counter()
    return max(0.0, (c1 - c0) / max(t1 - t0, 1e-9))


def main():
    ap = argparse.ArgumentParser(description="PACE scaler loop")
    ap.add_argument("--app", default="http://127.0.0.1:30080")
    ap.add_argument("--data", default=os.path.join(os.path.dirname(__file__), "data", "traffic.csv"))
    ap.add_argument("--strategy", choices=["cost-aware", "predictive-only", "off"], default="cost-aware",
                    help="'off' = Run A baseline: HPA alone decides, scaler only observes")
    ap.add_argument("--look-ahead", type=int, default=10, help="forecast window, minutes")
    ap.add_argument("--cycle", type=float, default=30.0, help="seconds between decisions")
    ap.add_argument("--dry-run", action="store_true", help="decide + log, never scale")
    ap.add_argument("--once", action="store_true", help="one cycle then exit (CI/testing)")
    args = ap.parse_args()

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "decisions.csv")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    new = not os.path.exists(out)

    print(f"PACE scaler | strategy={args.strategy} | look-ahead {args.look_ahead} min | "
          f"cycle {args.cycle:.0f}s | dry-run={args.dry_run}")
    while True:
        try:
            pods = current_pods()
            rps = live_rps(args.app, window_s=5)
            hist = pd.read_csv(args.data, parse_dates=["ts"])
            from forecaster import max_next_window  # noqa: local, cheap
            f = max_next_window(hist, look_ahead_min=args.look_ahead)
            # blend: expected load = max(snapshot now, forecast window max)
            expected = max(rps, f["rps_max"])

            if args.strategy == "off":
                line = (f"{datetime.now():%H:%M:%S} | rps now {rps:5.1f} | pods {pods:2d} "
                        f"| forecast {f['rps_max']:5.1f} ({f['engine']}) | strategy=off -> observing only")
                d = None
            else:
                d = DECIDERS[args.strategy](expected, f["ci_low"], f["ci_high"], pods)
                line = (f"{datetime.now():%H:%M:%S} | rps now {rps:5.1f} | pods {pods:2d} | "
                        f"{d.reason}")
                if d.pods != pods and not args.dry_run:
                    set_pods(d.pods)
                    line += f" | kubectl scale -> {d.pods}"

            print(line, flush=True)
            with open(out, "a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(["ts", "strategy", "rps_now", "fc_mean", "fc_high", "ci_low",
                                "current_pods", "target_pods"])
                    new = False
                w.writerow([datetime.now().isoformat(timespec="seconds"),
                            args.strategy, f"{rps:.1f}", f"{f['rps_mean']:.1f}",
                            f"{f['ci_high']:.1f}", f"{f['ci_low']:.1f}",
                            pods, (d.pods if d else "")])
        except Exception as e:  # keep the loop alive mid-demo
            print(f"{datetime.now():%H:%M:%S} | ERROR (continuing): {e}", flush=True)
        if args.once:
            break
        time.sleep(args.cycle)


if __name__ == "__main__":
    main()

"""Create synthetic exam-portal traffic history -> ml/data/traffic.csv.

14 days of 5-minute-resolution RPS: daily rhythm + a fat spike every day at
18:00 (the exam-registration window) + noise + occasional random spikes.
This CSV is what the forecaster trains on and what the decision layer is
unit-tested against — no cluster needed (2-day-plan Day 1, Sushrita's row).
"""
import os
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "traffic.csv")


def main():
    rng = np.random.default_rng(42)
    steps = 14 * 24 * 12  # 14 days @ 5-min resolution
    ts = pd.date_range(end=datetime.now().replace(second=0, microsecond=0),
                       periods=steps, freq="5min")

    hour = ts.hour.values + ts.minute.values / 60
    # daily rhythm: quiet nights, busy days, mild evening bump
    base = 6 + 4 * np.exp(-((hour - 14) ** 2) / 18) + 2 * np.exp(-((hour - 20) ** 2) / 6)
    rps = base + rng.normal(0, 0.8, steps)  # noise

    # the exam-registration window: every day 18:00-18:30 spikes hard
    reg_window = (hour >= 18) & (hour < 18.5)
    rps[reg_window] += rng.uniform(45, 60, reg_window.sum())
    # occasional random spikes (result-day panic), ~2% of intervals
    mask = rng.random(steps) < 0.02
    rps[mask] += rng.uniform(12, 25, mask.sum())

    rps = np.clip(rps, 1.0, None)
    df = pd.DataFrame({"ts": ts, "rps": rps.round(2)})
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    df.to_csv(OUT, index=False)
    print(f"wrote {len(df)} rows -> {OUT}")
    print(df.tail(3).to_string(index=False))


if __name__ == "__main__":
    main()

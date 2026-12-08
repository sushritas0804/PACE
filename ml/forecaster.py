"""Traffic forecaster — Prophet primary, pandas/seasonal fallback.

Interface (used by decision.py and scaler.py):

    forecast(history: pd.DataFrame, horizon: pd.DateOffset|steps) -> DataFrame[ds, yhat, yhat_lower, yhat_upper]

history needs columns [ts, rps] at regular intervals.
"""
import warnings

import numpy as np
import pandas as pd

FREQ = "5min"


def _forecast_prophet(df: pd.DataFrame, steps: int) -> pd.DataFrame:
    from prophet import Prophet  # noqa: deferred import — fallback must not depend on it

    m = Prophet(weekly_seasonality=True, daily_seasonality=True,
                yearly_seasonality=False, interval_width=0.95)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        m.fit(df.rename(columns={"ts": "ds", "rps": "y"}))
    future = m.make_future_dataframe(periods=steps, freq=FREQ, include_history=False)
    out = m.predict(future)[["ds", "yhat", "yhat_lower", "yhat_upper"]]
    out["yhat_lower"] = out["yhat_lower"].clip(lower=0)  # rps cannot be negative
    return out


def _forecast_fallback(df: pd.DataFrame, steps: int) -> pd.DataFrame:
    """Same-time-of-day mean + residual band. No ML deps — good enough for the demo."""
    df = df.copy()
    df["tod"] = df["ts"].dt.hour * 60 + df["ts"].dt.minute
    grouped = df.groupby("tod")["rps"]
    mean = grouped.mean()
    resid = float((df["rps"] - df["tod"].map(mean)).std())
    last = df["ts"].iloc[-1]
    future_ts = pd.date_range(last + pd.Timedelta(FREQ), periods=steps, freq=FREQ)
    tod = future_ts.hour * 60 + future_ts.minute
    yhat = tod.map(lambda m: float(mean.get(m, df["rps"].tail(96).mean())))
    return pd.DataFrame({
        "ds": future_ts,
        "yhat": yhat.values,
        "yhat_lower": (yhat - 2 * resid).clip(min=0).values,
        "yhat_upper": (yhat + 2 * resid).values,
    })


def forecast(df: pd.DataFrame, steps: int = 12) -> pd.DataFrame:
    """steps = number of 5-minute horizons to predict."""
    if len(df) < 96:  # < 8 hours of history → not enough to trust anything
        raise ValueError("need >= 96 rows of history")
    try:
        out = _forecast_prophet(df, steps)
        engine = "prophet"
    except Exception:  # wheels missing, too few rows for a season, whatever
        out = _forecast_fallback(df, steps)
        engine = "fallback"
    return out, engine


def max_next_window(df: pd.DataFrame, look_ahead_min: int = 10):
    """Live-loop helper: expected rps + 95% band for the next `look_ahead_min`."""
    steps = max(1, look_ahead_min // 5)
    fc, engine = forecast(df, steps=steps)
    return {
        "engine": engine,
        "rps_mean": float(fc["yhat"].mean()),
        "rps_max": float(fc["yhat"].max()),
        "ci_low": float(fc["yhat_lower"].min()),
        "ci_high": float(fc["yhat_upper"].max()),
        "horizon_end": fc["ds"].iloc[-1],
    }


if __name__ == "__main__":
    import argparse
    import os

    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(here, "data", "traffic.csv"))
    ap.add_argument("--steps", type=int, default=12, help="5-min steps ahead")
    ap.add_argument("--plot", action="store_true")
    a = ap.parse_args()

    df = pd.read_csv(a.data, parse_dates=["ts"])
    fc, engine = forecast(df, steps=a.steps)
    w = (fc["yhat_upper"] - fc["yhat_lower"]).mean()
    print(f"engine={engine}  steps={a.steps} ({a.steps * 5} min ahead)")
    print(fc.to_string(index=False, float_format=lambda v: f"{v:6.1f}"))
    print(f"mean CI width: +-{w / 2:.1f} rps  <- this is the confidence the decision layer uses")
    if a.plot:
        import matplotlib.pyplot as plt
        hist = df.tail(24 * 12)  # last 24 h
        fig, ax = plt.subplots(figsize=(11, 4))
        ax.plot(hist["ts"], hist["rps"], label="history", lw=.8)
        ax.plot(fc["ds"], fc["yhat"], label="forecast", color="tab:red")
        ax.fill_between(fc["ds"], fc["yhat_lower"], fc["yhat_upper"], alpha=.25, color="tab:red")
        ax.set_ylabel("requests / s"); ax.legend(); fig.autofmt_xdate()
        ax.set_title("PACE — traffic history & forecast")
        fig.tight_layout()
        p = os.path.join(here, "data", "forecast.png")
        fig.savefig(p, dpi=120)
        print("plot ->", p)

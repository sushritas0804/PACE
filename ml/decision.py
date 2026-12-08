"""Cost-aware decision layer — PACE's main contribution.

Takes the forecast (point estimate + 95% CI), the current pod count and a
cost model, and returns "scale to N pods" **with a one-line reason** that
reviewers can audit. Every scaling decision is traceable to
forecast -> confidence -> cost maths.

Strategies (exact names used in the 2-day plan):
  cost-aware      our approach — minimise expected cost incl. under-provision penalty
  predictive-only "simple ML scaling" (what most 2025 papers do) — size purely for
                  the point forecast; no cost reasoning, no CI usage
"""
import math
from dataclasses import dataclass, field


@dataclass
class CostModel:
    pod_capacity_rps: float = 20.0     # one pod serves ~20 rps (see app/main.py burn calibration)
    pod_cost_per_hour: float = 0.10    # defined cost model (synopsis: no real billing)
    under_penalty_per_rps_hour: float = 0.50   # proxy for SLO credits / lost users
    safety: float = 1.10               # 10% headroom on top of the CI upper bound
    min_pods: int = 2
    max_pods: int = 12


@dataclass
class Decision:
    pods: int
    strategy: str
    reason: str
    details: dict = field(default_factory=dict)


def _lowest_pods_for(rps: float, cm: CostModel) -> int:
    return max(cm.min_pods, math.ceil(rps / cm.pod_capacity_rps))


def decide_cost_aware(pred_rps: float, ci_low: float, ci_high: float,
                      current_pods: int, cm: CostModel | None = None) -> Decision:
    """Argmin over pod counts of: running cost + expected under-provisioning cost.

    Duolingo-simple version of the idea: below the CI upper bound every missing
    pod risks the penalty; above it every extra pod just burns money.
    The uncertainty (CI width) flows straight into the answer.
    """
    cm = cm or CostModel()
    point_pods = _lowest_pods_for(pred_rps, cm)
    upper_pods = _lowest_pods_for(ci_high * cm.safety, cm)
    candidates = range(min(point_pods, cm.min_pods), upper_pods + 1)

    best_n, best_cost = upper_pods, float("inf")
    for n in candidates:
        running = n * cm.pod_cost_per_hour
        uncovered = max(0.0, ci_high * cm.safety - n * cm.pod_capacity_rps)
        penalty = uncovered * cm.under_penalty_per_rps_hour
        total = running + penalty
        if total < best_cost:
            best_n, best_cost = n, total

    n = max(best_n, cm.min_pods)
    margin = n * cm.pod_capacity_rps - ci_high
    verdict = "HOLD" if n == current_pods else ("SCALE UP" if n > current_pods else "SCALE DOWN")
    reason = (
        f"forecast {pred_rps:.0f} rps +-{(ci_high - ci_low) / 2:.0f} (95% CI) | "
        f"worst case {ci_high:.0f}x{cm.safety:.2f}={ci_high * cm.safety:.0f} rps | "
        f"{n} pods cover {n * cm.pod_capacity_rps:.0f} rps (margin {margin:+.0f}) | "
        f"expected cost ${n * cm.pod_cost_per_hour:.2f}/h vs current "
        f"${current_pods * cm.pod_cost_per_hour:.2f}/h -> {verdict}"
    )
    return Decision(
        pods=n, strategy="cost-aware", reason=reason,
        details={"point_pods": point_pods, "upper_pods": upper_pods,
                 "expected_cost_per_hour": round(best_cost, 3)},
    )


def decide_predictive_only(pred_rps: float, ci_low: float, ci_high: float,
                           current_pods: int, cm: CostModel | None = None) -> Decision:
    """'Simple ML predictive' — trusts the point forecast, ignores confidence AND cost."""
    cm = cm or CostModel()
    n = _lowest_pods_for(pred_rps, cm)
    verdict = "HOLD" if n == current_pods else ("SCALE UP" if n > current_pods else "SCALE DOWN")
    reason = (
        f"forecast {pred_rps:.0f} rps -> {n} pods = exactly the point forecast "
        f"(CI {ci_low:.0f}-{ci_high:.0f} ignored, no cost term) -> {verdict}"
    )
    return Decision(pods=n, strategy="predictive-only", reason=reason,
                    details={"point_pods": n})


DECIDERS = {"cost-aware": decide_cost_aware, "predictive-only": decide_predictive_only}


if __name__ == "__main__":
    # Self-test on the three moments the demo story needs:
    cm = CostModel()
    quiet = decide_cost_aware(5, 3.5, 6.5, current_pods=2, cm=cm)
    ramp = decide_cost_aware(38, 30, 47, current_pods=2, cm=cm)
    after = decide_cost_aware(9, 5, 13, current_pods=6, cm=cm)
    for d in (quiet, ramp, after):
        print(f"[{d.strategy}] -> {d.pods} pods\n    {d.reason}\n")

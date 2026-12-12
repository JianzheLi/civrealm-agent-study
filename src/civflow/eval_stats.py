"""Statistical tests (Wilson CI, exact paired McNemar, Holm-corrected Wilcoxon/MWU, Pareto front)."""
import math


def wilson_ci_95(k: int, n: int, z: float = 1.959963984540054):
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) / n) + (z * z) / (4.0 * n * n))
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def exact_mcnemar_pvalue(b_only: int, c_only: int) -> float:
    """Two-sided exact binomial McNemar p-value on discordant pairs (b: A=1,B=0; c: A=0,B=1)."""
    n = b_only + c_only
    if n == 0:
        return 1.0
    k = min(b_only, c_only)
    # Cumulative binomial tail sum_{i=0..k} C(n, i) * 0.5^n
    tail = sum(math.comb(n, i) for i in range(k + 1)) * (0.5 ** n)
    return min(1.0, 2.0 * tail)


def holm_bonferroni(p_values: list[float]) -> list[float]:
    m = len(p_values)
    indexed = sorted(enumerate(p_values), key=lambda kv: kv[1])
    adjusted = [0.0] * m
    running_max = 0.0
    for rank, (orig_idx, p) in enumerate(indexed):
        adj = min(1.0, p * (m - rank))
        running_max = max(running_max, adj)
        adjusted[orig_idx] = round(running_max, 6)
    return adjusted


def pareto_frontier(points: list[dict], cost_key="avg_cost_usd", score_key="macro_e2e_sr"):
    """Return Pareto-optimal points minimizing cost_key and maximizing score_key."""
    pts = sorted(points, key=lambda x: (x[cost_key], -x[score_key]))
    front = []
    best_score = -1e9
    for pt in pts:
        if pt[score_key] > best_score + 1e-9:
            front.append(pt)
            best_score = pt[score_key]
    return front

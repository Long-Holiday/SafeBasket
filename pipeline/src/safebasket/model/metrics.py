from __future__ import annotations

import numpy as np

from safebasket.contracts.calibration import (
    EvaluationMetrics,
)

from .impulse_curve import (
    Vector,
)


def _weighted_roc_auc(probs: Vector, pos: Vector, neg: Vector) -> float | None:
    total_pos = float(pos.sum())
    total_neg = float(neg.sum())
    if total_pos <= 0 or total_neg <= 0:
        return None
    order = np.argsort(probs, kind="mergesort")
    p_s, pos_s, neg_s = probs[order], pos[order], neg[order]
    cum_neg = 0.0
    concordant = 0.0
    i = 0
    n = len(p_s)
    while i < n:
        j = i + 1
        while j < n and p_s[j] == p_s[i]:
            j += 1
        g_pos = float(pos_s[i:j].sum())
        g_neg = float(neg_s[i:j].sum())
        concordant += g_pos * (cum_neg + 0.5 * g_neg)
        cum_neg += g_neg
        i = j
    auc = concordant / (total_pos * total_neg)
    return float(min(1.0, max(0.0, auc)))


def _weighted_pr_auc(probs: Vector, pos: Vector, neg: Vector) -> float | None:
    total_pos = float(pos.sum())
    if total_pos <= 0 or float(neg.sum()) <= 0:
        return None
    order = np.argsort(-probs, kind="mergesort")
    p_s, pos_s, neg_s = probs[order], pos[order], neg[order]
    tp = 0.0
    fp = 0.0
    ap = 0.0
    i = 0
    n = len(p_s)
    while i < n:
        j = i + 1
        while j < n and p_s[j] == p_s[i]:
            j += 1
        g_pos = float(pos_s[i:j].sum())
        g_neg = float(neg_s[i:j].sum())
        tp += g_pos
        fp += g_neg
        if g_pos > 0:
            ap += (g_pos / total_pos) * (tp / (tp + fp))
        i = j
    return float(min(1.0, max(0.0, ap)))


def _top_k_lift(probs: Vector, samples: Vector, fails: Vector, frac: float = 0.10) -> float | None:
    total_n = float(samples.sum())
    total_k = float(fails.sum())
    if total_n <= 0 or total_k <= 0:
        return None
    budget = frac * total_n
    if budget <= 0:
        return None
    base_rate = total_k / total_n
    order = np.argsort(-probs, kind="mergesort")
    starts = np.r_[0, np.flatnonzero(np.diff(probs[order])) + 1]
    group_n = np.add.reduceat(samples[order], starts)
    group_k = np.add.reduceat(fails[order], starts)
    rem = budget
    top_k = 0.0
    for n_i, k_i in zip(group_n, group_k, strict=True):
        if n_i <= 0:
            continue
        take = min(rem, n_i)
        top_k += k_i * (take / n_i)
        rem -= take
        if rem <= 1e-12:
            break
    return float((top_k / budget) / base_rate)


def evaluate_predictions(
    probs: Vector,
    samples: Vector,
    fails: Vector,
    baseline_probs: Vector | None = None,
    n_bins: int = 10,
) -> EvaluationMetrics:
    p = np.clip(np.asarray(probs, dtype=np.float64), 1e-7, 1.0 - 1e-7)
    n = np.asarray(samples, dtype=np.float64)
    k = np.asarray(fails, dtype=np.float64)
    neg = n - k
    total_n = float(n.sum())
    total_k = float(k.sum())
    if total_n <= 0:
        raise ValueError("Cannot evaluate empty inspection set")
    base_rate = total_k / total_n
    log_loss = float(-(k * np.log(p) + neg * np.log1p(-p)).sum() / total_n)
    brier = float((k * ((p - 1.0) ** 2) + neg * (p**2)).sum() / total_n)
    uncertainty = float(base_rate * (1.0 - base_rate))

    bin_ids = np.minimum(n_bins - 1, np.floor(p * n_bins).astype(int))
    reliability = 0.0
    resolution = 0.0
    ece = 0.0
    for b in range(n_bins):
        mask = bin_ids == b
        bn = float(n[mask].sum())
        if bn <= 0:
            continue
        p_bar = float((n[mask] * p[mask]).sum() / bn)
        o_bar = float(k[mask].sum() / bn)
        w = bn / total_n
        reliability += w * ((p_bar - o_bar) ** 2)
        resolution += w * ((o_bar - base_rate) ** 2)
        ece += w * abs(p_bar - o_bar)

    if baseline_probs is not None:
        bp = np.clip(np.asarray(baseline_probs, dtype=np.float64), 1e-7, 1.0 - 1e-7)
        ref_brier = float((k * ((bp - 1.0) ** 2) + neg * (bp**2)).sum() / total_n)
    else:
        ref_brier = uncertainty
    bss = 1.0 - (brier / ref_brier) if ref_brier > 0 else 0.0

    return EvaluationMetrics(
        sample_total=int(round(total_n)),
        fail_total=int(round(total_k)),
        base_rate=float(min(1.0, max(0.0, base_rate))),
        log_loss=max(0.0, log_loss),
        brier_score=max(0.0, brier),
        brier_skill_score=float(bss),
        reliability=max(0.0, reliability),
        resolution=max(0.0, resolution),
        uncertainty=max(0.0, uncertainty),
        ece=max(0.0, ece),
        roc_auc=_weighted_roc_auc(p, k, neg),
        pr_auc=_weighted_pr_auc(p, k, neg),
        top_10pct_lift=_top_k_lift(p, n, k, frac=0.10),
    )

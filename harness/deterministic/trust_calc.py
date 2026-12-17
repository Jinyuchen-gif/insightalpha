"""Deterministic management-credibility calculators.

Two modules:

1. Promise-vs-actual scorecard ("画饼率积分卡")
   - deviation_pct: (actual - guidance) / guidance, signed. Negative = over-promised.
   - credibility_score: 0–100, weighted by recency; rewards meeting/beating guidance
     and penalises misses, with harsher penalty for large misses.
   - conservatism_score: 0–100, how much guidance UNDERstates actuals (negative
     deviation = conservative, i.e. delivered more than promised).

2. Earnings-call avoidance radar ("回避雷达")
   - tone_shift: detect a transition from bullish -> neutral -> cautious -> evasive.
   - evasion_signal: flag an "evasive" tone on a previously bullish/neutral topic.
   - lead_growth_decay: compare actual growth after the tone shift vs. before, to
     warn whether the shift preceded a slowdown.

All functions are pure and round half-up via finance_calc._r2.
"""

from harness.deterministic.finance_calc import _r2

# tone ordering for shift detection
TONE_ORDER = {"bullish": 0, "neutral": 1, "cautious": 2, "evasive": 3}


def deviation_pct(guidance: float, actual: float) -> float:
    """Signed deviation: (actual - guidance)/guidance * 100.

    Positive => beat guidance (over-delivered). Negative => missed (over-promised).
    """
    if guidance <= 0:
        raise ValueError("guidance must be positive")
    return _r2((actual - guidance) / guidance * 100.0)


def credibility_score(promises: list) -> dict:
    """Score management's track record 0–100.

    Each promise contributes a penalty based on its miss (negative deviation).
    Recency-weighted: later years count more (weight = year index + 1).
    """
    weights = []
    for i, p in enumerate(promises):
        dev = deviation_pct(p["guidance_pct"], p["actual_pct"])
        # a miss (negative dev) is bad; a beat (positive dev) is good.
        if dev >= 0:
            contrib = 1.0
        elif dev >= -5:
            contrib = 0.8
        elif dev >= -15:
            contrib = 0.5
        elif dev >= -30:
            contrib = 0.2
        else:
            contrib = 0.0
        weights.append(((i + 1), contrib, dev))

    total_w = sum(w for w, _, _ in weights)
    weighted = sum(w * c for w, c, _ in weights)
    score = _r2(weighted / total_w * 100.0)

    # conservatism: how much guidance understates actuals (mean of positive dev),
    # mapped 0–100 (0 = aggressive/over-promises, 100 = very conservative).
    devs = [d for _, _, d in weights]
    mean_dev = sum(devs) / len(devs)
    conservatism = _r2(max(0.0, min(100.0, 50.0 + mean_dev * 2.0)))

    return {"credibility_score": score, "conservatism_score": conservatism,
            "mean_deviation_pct": _r2(mean_dev),
            "details": [{"item": p["item"], "year": p["year"],
                         "guidance": p["guidance_pct"], "actual": p["actual_pct"],
                         "deviation_pct": d, "source": p["source"]}
                        for p, (_, _, d) in zip(promises, weights)]}


def tone_shift_scan(transcripts: list) -> dict:
    """Detect bullish->evasive transitions and whether they preceded a slowdown.

    Returns:
        shifts: list of {topic, from_tone, to_tone, period}
        evasion_flags: list of evasive periods on previously non-evasive topics
        lead_growth_decay_pct: growth change after the first shift (signed)
    """
    shifts, evasion_flags = [], []
    tone_by_topic = {}
    for t in transcripts:
        topic, tone = t["topic"], t["tone"]
        prev = tone_by_topic.get(topic)
        if prev is not None and TONE_ORDER[tone] > TONE_ORDER[prev]:
            shifts.append({"topic": topic, "from_tone": prev, "to_tone": tone,
                           "period": t["period"]})
        if tone == "evasive":
            evasion_flags.append({"topic": topic, "period": t["period"],
                                  "phrase": t["phrase"]})
        tone_by_topic[topic] = tone

    # lead-lag: compare mean actual growth before vs. after the first shift
    growths = [t["actual_growth_pct"] for t in transcripts]
    first_shift_idx = None
    tone_by_topic = {}
    for i, t in enumerate(transcripts):
        topic, tone = t["topic"], t["tone"]
        prev = tone_by_topic.get(topic)
        if prev is not None and TONE_ORDER[tone] > TONE_ORDER[prev]:
            first_shift_idx = i
            break
        tone_by_topic[topic] = tone

    if first_shift_idx is None or first_shift_idx == 0:
        lead_growth_decay = 0.0
    else:
        before = sum(growths[:first_shift_idx]) / first_shift_idx
        after = sum(growths[first_shift_idx:]) / (len(growths) - first_shift_idx)
        lead_growth_decay = _r2(after - before)

    return {"shifts": shifts, "evasion_flags": evasion_flags,
            "lead_growth_decay_pct": lead_growth_decay,
            "first_shift_period": shifts[0]["period"] if shifts else None}

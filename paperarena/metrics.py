"""Portfolio and trade metrics. Pure functions over exact decimals.

These describe a sample. None of them estimates future expected value.
"""
from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
from typing import List, Optional, Sequence

from .money import D, floor_shares

ZERO = Decimal("0")


def max_drawdown(equities: Sequence) -> dict:
    """Largest decline from the RUNNING high (a lower local peak never resets it).

    Returns peak, trough, their 0-based indexes, dollars, pct (of the peak) and
    recovery_index: the first later observation at or above that peak, or None.
    """
    vals = [D(v) for v in equities]
    if not vals:
        raise ValueError("no equity values")
    run_peak, run_i = vals[0], 0
    best = {"peak": vals[0], "peak_index": 0, "trough": vals[0], "trough_index": 0, "dollars": ZERO}
    for i, v in enumerate(vals):
        if v > run_peak:
            run_peak, run_i = v, i
        dd = run_peak - v
        if dd > best["dollars"]:
            best = {"peak": run_peak, "peak_index": run_i, "trough": v, "trough_index": i, "dollars": dd}
    best["pct"] = (best["dollars"] / best["peak"] * 100) if best["peak"] else ZERO
    rec = None
    if best["dollars"] > 0:
        for j in range(best["trough_index"] + 1, len(vals)):
            if vals[j] >= best["peak"]:
                rec = j
                break
    best["recovery_index"] = rec
    return best


def time_weighted_return(start, periods: Sequence[dict]) -> dict:
    """Link sub-period growth factors around external flows (NOT an arithmetic mean).

    periods: [{"end_before_flow": value, "flow": deposit(+)/withdrawal(-)}, ...]
    The flow lands after that period's end value. Returns twr (fraction),
    ending value, net flows and net dollar gain excluding flows.
    """
    value = D(start)
    begin = value
    factor = Fraction(1)
    flows = ZERO
    for p in periods:
        end = D(p["end_before_flow"])
        if value <= 0:
            raise ValueError("sub-period starts with no capital")
        factor *= Fraction(end) / Fraction(value)
        flow = D(p.get("flow", 0))
        flows += flow
        value = end + flow
    return {"twr": factor - 1, "ending_value": value, "net_flows": flows,
            "net_dollar_gain": value - begin - flows}


def compound(start, returns_pct: Sequence, cost_pct_points=0) -> List[Decimal]:
    """Reinvested wealth path. Each net return = quoted return minus cost, in
    percentage points. Returns [start, after period 1, ...]."""
    w = D(start)
    path = [w]
    for r in returns_pct:
        w = w * (1 + (D(r) - D(cost_pct_points)) / 100)
        path.append(w)
    return path


def trade_stats(gross_pnls: Sequence, round_trip_fee=0) -> dict:
    """Sample statistics for completed trades of equal size."""
    g = [D(x) for x in gross_pnls]
    fee = D(round_trip_fee)
    n = len(g)
    if n == 0:
        raise ValueError("no trades")
    net = [x - fee for x in g]
    wins = [x for x in g if x > 0]
    losses = [-x for x in g if x < 0]
    out = {
        "trades": n, "gross_wins": len(wins), "gross_win_rate": Fraction(len(wins), n),
        "net": net, "net_wins": sum(1 for x in net if x > 0),
        "total_gross": sum(g, ZERO), "total_fees": fee * n, "total_net": sum(net, ZERO),
        "gross_ev": Fraction(sum(g, ZERO)) / n, "net_ev": Fraction(sum(net, ZERO)) / n,
        "breakeven_round_trip_fee": Fraction(sum(g, ZERO)) / n,
        "avg_gross_win": (Fraction(sum(wins, ZERO)) / len(wins)) if wins else None,
        "avg_gross_loss": (Fraction(sum(losses, ZERO)) / len(losses)) if losses else None,
    }
    w, l = out["avg_gross_win"], out["avg_gross_loss"]
    out["breakeven_win_rate"] = ((l + Fraction(fee)) / (w + l)) if (w is not None and l is not None) else None
    return out


def max_shares_for_risk(cash, loss_budget, entry, stop, fee_per_fill, fills: int = 2) -> dict:
    """Whole-share size from a planned loss budget (fees included) and a cash cap.

    planned loss = shares x (entry - stop) + fee_per_fill x fills. The stop is
    an EXPECTED fill; a gap through it can exceed the plan.
    """
    cash, budget, entry, stop, fee = D(cash), D(loss_budget), D(entry), D(stop), D(fee_per_fill)
    risk = entry - stop
    if risk <= 0:
        raise ValueError("stop must be below entry for a long position")
    by_risk = floor_shares(budget - fee * fills, risk)
    by_cash = floor_shares(cash - fee, entry)
    shares = max(0, min(by_risk, by_cash))
    return {"shares": shares, "by_risk": by_risk, "by_cash": by_cash,
            "binding": "cash" if by_cash < by_risk else "risk",
            "planned_loss": (risk * shares + fee * fills) if shares else ZERO,
            "cash_after_entry": cash - entry * shares - (fee if shares else ZERO)}


def sma(closes: Sequence, window: int) -> Decimal:
    """Simple moving average of the LAST `window` closes, unrounded."""
    c = [D(x) for x in closes]
    if len(c) < window:
        raise ValueError("need %d closes, have %d" % (window, len(c)))
    return sum(c[-window:], ZERO) / window


def equal_weight_return(returns_pct: Sequence) -> Fraction:
    """Buy-and-hold return of equal starting dollars, no rebalancing. Delisted
    names must stay in as -100, or the result is survivorship-biased."""
    r = [Fraction(D(x)) for x in returns_pct]
    return sum(r, Fraction(0)) / len(r)


def last_usable_feature_session(cutoff_session: int, label_horizon: int) -> int:
    """Last feature date whose label (next `label_horizon` sessions, inclusive)
    is fully observable at the cutoff."""
    return cutoff_session - label_horizon


def first_use_of_publication(published_session_index: int, before_close: bool) -> dict:
    """Session indexes at which a publication can first inform a close decision
    and a next-open execution. If it is published at or after that session's
    close, the first decision is the NEXT session's close."""
    decide = published_session_index if before_close else published_session_index + 1
    return {"decision_session": decide, "execution_session": decide + 1}

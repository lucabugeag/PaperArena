"""Shared-cash comparison: several stocks drawing on ONE balance per strategy.

This is a separate study tool, rules version "shared-cash-1". It never changes
an arena-1 report. It reuses the frozen arena-1 target rules (buy_and_hold,
momentum1, sma5, breakout10), the eleven warm-up closes, whole shares, the
ten-share cap per stock and the one-dollar fee per filled order, and changes
one thing: every strategy has a single cash balance that all its stocks must
share. No strategy shares cash with another strategy.

At a scored open, for one strategy
  1. Exits first, in label order: a stock whose previous-close target is flat
     and that is held is sold in full at its open, one fee per order.
  2. Entry requests: every stock that is flat (no shares) and whose
     previous-close target is long. Cash from step 1 is available.
  3. Allocation: one share at a time in repeated passes over the requests in
     exact label order. The first share of a stock costs its open plus the
     order fee; later shares cost the open. A share that is not affordable is
     skipped. A stock stops at the cap. Allocation ends when a whole pass
     grants nothing.
  4. One order per stock is booked for its whole allocation. A stock granted
     nothing books no order and pays nothing; it may ask again at a later open
     while it is flat and its target is long. A partial position is held as it
     is, never topped up, until its target goes flat.
At the last scored close everything still held is sold at that close with the
normal fee, including shares bought at that day's open.

The label order is a teaching convention. It can favour earlier labels when
cash runs short. It is the same for every strategy and the benchmark.
"""
from __future__ import annotations

import argparse
import csv
import functools
import hashlib
import io
import json
import os
import sys
import threading
from decimal import Context, Decimal, Inexact, ROUND_HALF_EVEN, getcontext, localcontext
from fractions import Fraction
from typing import Dict, List, Optional, Sequence, Tuple

from . import arena
from .backtest import DataError, read_open_close_rows

SCHEMA = "paperarena.shared_portfolio/1"
RULES_VERSION = "shared-cash-1"
TARGET_RULES = arena.RULES_VERSION          # the target definitions are arena-1's
WARMUP = arena.WARMUP
DEFAULT_CASH = arena.DEFAULT_CASH
DEFAULT_CAP = arena.DEFAULT_CAP
DEFAULT_FEE = arena.DEFAULT_FEE
ZERO = Decimal("0")
PCT = Decimal("0.000001")

FILES = ["shared-portfolio.json", "summary.csv", "days.csv", "positions.csv", "requests.csv", "fills.csv",
         "report.md"]

LIMITS = [
    "Paper simulation on daily open and close prints. It is not evidence of future returns.",
    "Fills are modelled at the open print and, for the final sale, at the last close print. There is no "
    "spread, slippage, interest, borrowing or leverage.",
    "Price only: no dividends, splits or other corporate actions are applied.",
    "The label-order allocation is a fixed teaching convention. It can favour earlier labels when cash is "
    "short. It was not chosen by looking at results and must not be tuned on them.",
    "One balance per strategy. This is a different experiment from summing separately funded accounts, "
    "and the two must not be mixed in one total.",
]


class PortfolioProblem(Exception):
    """The inputs cannot be replayed as one shared portfolio."""


def _d(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


def _m(x) -> str:
    return format(_d(x), "f")


# Money is added, subtracted and multiplied by whole share counts only, so every amount has an exact decimal
# value. Decimal's ordinary context keeps 28 significant digits and would silently round a longer result
# (10,000 - 6000.125 + 6001.13000000000000000000000000000000001 needs 39). The accounting therefore runs in
# EXACT, which keeps every digit and refuses, instead of rounding, a result that would not fit.
EXACT_DIGITS = 100000
EXACT = Context(prec=EXACT_DIGITS, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999, traps=[Inexact])
ORDINARY = Context(prec=28, rounding=ROUND_HALF_EVEN)     # the six-decimal percentages, as always


def exact_money():
    """with exact_money(): Decimal +, - and * keep every digit, or raise decimal.Inexact."""
    return localcontext(EXACT)


def _exact(fn):
    """Run accounting in EXACT and preserve the caller's context for custom rules."""
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        outer = getcontext()
        if outer.prec == EXACT_DIGITS and outer.traps[Inexact]:
            return fn(*args, **kwargs)
        with localcontext(EXACT):
            _OUTER.append(outer.copy())
            try:
                return fn(*args, **kwargs)
            except Inexact:
                raise PortfolioProblem("an amount needs more than %d digits to be kept exactly" % EXACT_DIGITS)
            finally:
                _OUTER.pop()
    return wrapped


class _Outer(threading.local):
    def __init__(self):
        self.stack = []

    def append(self, context):
        self.stack.append(context)

    def pop(self):
        self.stack.pop()

    def current(self):
        return self.stack[0] if self.stack else None


_OUTER = _Outer()


def _pct(fr: Fraction) -> str:
    q = ORDINARY.divide(Decimal(fr.numerator), Decimal(fr.denominator))
    return format(q.quantize(PCT, rounding=ROUND_HALF_EVEN, context=ORDINARY), "f")


# ------------------------------------------------------------- the allocation
@_exact
def allocate(cash, requests: Sequence[Tuple[str, Decimal]], cap: int = DEFAULT_CAP, fee=DEFAULT_FEE):
    """Share one cash balance among entry requests.

    requests: (label, open price) pairs. Returns (shares by label, cash left,
    passes). Pure arithmetic: it knows nothing about targets or later prices.
    """
    cash, fee = _d(cash), _d(fee)
    order = sorted(requests, key=lambda r: r[0])
    labels = [r[0] for r in order]
    if len(set(labels)) != len(labels):
        raise PortfolioProblem("a stock asked to enter twice at one open")
    shares = {label: 0 for label in labels}
    passes = 0
    while True:
        granted = False
        passes += 1
        for label, price in order:
            if shares[label] >= cap:
                continue
            cost = _d(price) + (fee if shares[label] == 0 else ZERO)
            if cost <= cash:
                cash -= cost
                shares[label] += 1
                granted = True
        if not granted:
            break
    return shares, cash, passes


# ------------------------------------------------------------------ one book
class Book:
    """One strategy, one cash balance, many stocks. Fed one session at a time."""

    def __init__(self, spec: dict, symbols: Sequence[str], cash, cap: int, fee):
        self.id = spec["id"]
        self.role = spec["role"]
        self.rule = spec["rule"]
        self.symbols = sorted(symbols)
        self.cap = cap
        self.fee = _d(fee)
        self.start = _d(cash)
        self.cash = _d(cash)
        self.closes: Dict[str, List[Decimal]] = {s: [] for s in self.symbols}
        self.target: Dict[str, bool] = {s: False for s in self.symbols}
        self.held: Dict[str, int] = {s: 0 for s in self.symbols}
        self.entry: Dict[str, Optional[dict]] = {s: None for s in self.symbols}
        self.days: List[dict] = []
        self.fills: List[dict] = []
        self.requests: List[dict] = []
        self.decisions: List[dict] = []
        self.done = False

    def seed(self, closes: Dict[str, Decimal]) -> None:
        for s in self.symbols:
            self.closes[s].append(closes[s])

    def decide(self, date: str) -> None:
        ordinary = _OUTER.current()
        for s in self.symbols:
            if self.rule is arena.sma5:
                # The original predicate compares five times the close with a sum.
                # Rounding that sum can change a strict inequality into equality.
                with exact_money():
                    target, basis = self.rule(tuple(self.closes[s]), self.target[s])
            elif ordinary is None:
                target, basis = self.rule(tuple(self.closes[s]), self.target[s])
            else:
                with localcontext(ordinary):
                    target, basis = self.rule(tuple(self.closes[s]), self.target[s])
            self.target[s] = bool(target)
            self.decisions.append({"strategy": self.id, "date": date, "symbol": s,
                                   "close": _m(self.closes[s][-1]),
                                   "target_for_next_open": "long" if self.target[s] else "flat", "basis": basis})

    def _sell(self, date: str, session: str, s: str, price: Decimal, reason: str, final: bool) -> dict:
        qty, ent = self.held[s], self.entry[s]
        self.cash += qty * price - self.fee
        self.held[s], self.entry[s] = 0, None
        gross = qty * (price - _d(ent["price"]))
        same_day = ent["date"] == date
        f = {"strategy": self.id, "date": date, "session": session, "side": "sell", "symbol": s, "qty": qty,
             "price": _m(price), "fee": _m(self.fee), "cash_after": _m(self.cash), "reason": reason,
             "entry_date": ent["date"], "entry_price": ent["price"], "gross": _m(gross),
             "net": _m(gross - 2 * self.fee),
             "held_overnight": not same_day,
             "holding": ("bought and sold on the last scored day" if same_day else "held overnight"),
             "same_day_final_liquidation": bool(final and same_day)}
        self.fills.append(f)
        return f

    def on_open(self, date: str, opens: Dict[str, Decimal]) -> None:
        day = {"date": date, "opening_cash": _m(self.cash),
               "targets": {s: ("long" if self.target[s] else "flat") for s in self.symbols}}
        exits = []
        for s in self.symbols:
            if not self.target[s] and self.held[s] > 0:
                exits.append(self._sell(date, "open", s, opens[s], "target flat: exit in full", False))
        day["exits"] = exits
        day["cash_after_exits"] = _m(self.cash)
        asking = [(s, opens[s]) for s in self.symbols if self.target[s] and self.held[s] == 0]
        grant, cash_left, passes = allocate(self.cash, asking, self.cap, self.fee)
        entries, reqs = [], []
        for s, price in asking:
            n = grant[s]
            if n:
                self.cash -= n * price + self.fee
                self.held[s] = n
                self.entry[s] = {"date": date, "price": _m(price)}
                f = {"strategy": self.id, "date": date, "session": "open", "side": "buy", "symbol": s, "qty": n,
                     "price": _m(price), "fee": _m(self.fee), "cash_after": _m(self.cash),
                     "reason": "target long: shared allocation, %d of %d" % (n, self.cap)}
                self.fills.append(f)
                entries.append(f)
            outcome = "full" if n == self.cap else ("partial" if n else "none")
            note = {"full": "cap reached",
                    "partial": "cash ran out: %d of %d shares; held without topping up" % (n, self.cap),
                    "none": "no share affordable with the fee; no order and no fee; may ask again"}[outcome]
            r = {"strategy": self.id, "date": date, "symbol": s, "open": _m(price), "asked": self.cap,
                 "granted": n, "short_by": self.cap - n, "outcome": outcome,
                 "cost": _m(n * price + (self.fee if n else ZERO)), "fee": _m(self.fee if n else ZERO),
                 "note": note}
            reqs.append(r)
            self.requests.append(r)
        if self.cash != cash_left:
            raise AssertionError("allocation and booked cash differ")
        if self.cash < 0:
            raise AssertionError("cash went negative")
        day["cash_before_entries"] = day["cash_after_exits"]
        day["requests"] = reqs
        day["allocation_passes"] = passes if asking else 0
        day["entries"] = entries
        self.days.append(day)

    def on_close(self, date: str, closes: Dict[str, Decimal]) -> None:
        self.seed(closes)
        day = self.days[-1]
        holdings, value = {}, ZERO
        for s in self.symbols:
            if self.held[s]:
                v = self.held[s] * closes[s]
                value += v
                holdings[s] = {"shares": self.held[s], "close": _m(closes[s]), "value": _m(v),
                               "entry_date": self.entry[s]["date"], "entry_price": self.entry[s]["price"]}
        day["shares"] = {s: self.held[s] for s in self.symbols}
        day["holdings"] = holdings
        day["cash"] = _m(self.cash)
        day["position_value"] = _m(value)
        day["marked_equity"] = _m(self.cash + value)
        day["closing_equity"] = day["marked_equity"]
        day["final_day"] = False
        day["liquidation"] = []
        self.decide(date)
        day["targets_for_next_open"] = {s: ("long" if self.target[s] else "flat") for s in self.symbols}

    def liquidate(self) -> None:
        if self.done or not self.days:
            return
        self.done = True
        day = self.days[-1]
        date = day["date"]
        day["final_day"] = True
        day["targets_for_next_open_note"] = "last scored close: no next open, these targets never fill"
        for s in self.symbols:
            if self.held[s] > 0:
                day["liquidation"].append(self._sell(date, "close", s, self.closes[s][-1],
                                                     "compulsory sale at the last scored close", True))
        day["cash_after_liquidation"] = _m(self.cash)
        day["closing_equity"] = _m(self.cash)

    def finish_days(self) -> None:
        for day in self.days:
            fills = day["exits"] + day["entries"] + day["liquidation"]
            buys = sum((f["qty"] * _d(f["price"]) for f in fills if f["side"] == "buy"), ZERO)
            sells = sum((f["qty"] * _d(f["price"]) for f in fills if f["side"] == "sell"), ZERO)
            day["bought"], day["sold"] = _m(buys), _m(sells)
            day["turnover"] = _m(buys + sells)
            day["fees"] = _m(sum((_d(f["fee"]) for f in fills), ZERO))
            day["orders"] = len(fills)


# ------------------------------------------------------------------- the run
@_exact
def run_portfolio(tapes: Dict[str, Sequence], holdout_start: str, cash=DEFAULT_CASH, cap: int = DEFAULT_CAP,
                  fee=DEFAULT_FEE, strategies: Optional[Sequence[dict]] = None) -> dict:
    """tapes: label -> [(date, open, close)]. Every stock must have the same
    sessions from the first warm-up session to the end."""
    cash, fee = _d(cash), _d(fee)
    if cash <= 0:
        raise PortfolioProblem("starting cash must be positive")
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
        raise PortfolioProblem("the share cap must be a whole number of at least 1")
    if fee < 0:
        raise PortfolioProblem("the fee cannot be negative")
    if not tapes:
        raise PortfolioProblem("no stocks were given")
    symbols = sorted(tapes)
    used: Dict[str, list] = {}
    for s in symbols:
        rows = [(d, _d(o), _d(c)) for d, o, c in tapes[s]]
        dates = [r[0] for r in rows]
        if dates != sorted(set(dates)):
            raise PortfolioProblem("%s: sessions must be unique and in date order" % s)
        if holdout_start not in dates:
            raise PortfolioProblem("%s: the first scored day %s is not a session in its file" % (s, holdout_start))
        i = dates.index(holdout_start)
        if i < WARMUP:
            raise PortfolioProblem("%s: needs %d sessions before %s for warm-up, has %d"
                                   % (s, WARMUP, holdout_start, i))
        used[s] = rows[i - WARMUP:]
    calendar = [r[0] for r in used[symbols[0]]]
    for s in symbols:
        if [r[0] for r in used[s]] != calendar:
            raise PortfolioProblem("%s does not have the same sessions as %s from warm-up to the end; "
                                   "a shared balance needs one calendar" % (s, symbols[0]))
    specs = list(strategies if strategies is not None else arena.STRATEGIES)
    books = [Book(spec, symbols, cash, cap, fee) for spec in specs]
    for b in books:
        for k in range(WARMUP):
            b.seed({s: used[s][k][2] for s in symbols})
        b.decide(calendar[WARMUP - 1])
        for k in range(WARMUP, len(calendar)):      # one session at a time: nothing ahead is visible
            b.on_open(calendar[k], {s: used[s][k][1] for s in symbols})
            b.on_close(calendar[k], {s: used[s][k][2] for s in symbols})
        b.liquidate()
        b.finish_days()
        if any(b.held.values()):
            raise AssertionError("shares left after the final sale")
    return {"books": books, "symbols": symbols, "calendar": calendar, "used": used,
            "parameters": {"starting_cash_per_strategy": _m(cash), "share_cap_per_stock": cap,
                           "fee_per_filled_order": _m(fee), "warmup_sessions": WARMUP,
                           "holdout_start": holdout_start}}


@_exact
def drawdown(series: Sequence[Decimal], labels: Sequence[str]) -> dict:
    """Largest fall from the running high of closing equity, starting cash first."""
    peak, peak_i = series[0], 0
    best_d = {"amount": ZERO, "peak": series[0], "peak_at": labels[0], "trough": series[0], "trough_at": labels[0]}
    best_p = dict(best_d, fraction=Fraction(0))
    for i, v in enumerate(series):
        if v > peak:
            peak, peak_i = v, i
        fall = peak - v
        if fall > best_d["amount"]:
            best_d = {"amount": fall, "peak": peak, "peak_at": labels[peak_i], "trough": v, "trough_at": labels[i]}
        frac = Fraction(fall) / Fraction(peak)
        if frac > best_p["fraction"]:
            best_p = {"amount": fall, "peak": peak, "peak_at": labels[peak_i], "trough": v, "trough_at": labels[i],
                      "fraction": frac}

    def text(b):
        return {"amount": _m(b["amount"]), "peak": _m(b["peak"]), "peak_at": b["peak_at"],
                "trough": _m(b["trough"]), "trough_at": b["trough_at"]}
    out = {"largest_dollar_fall": text(best_d), "largest_percent_fall": text(best_p)}
    out["largest_percent_fall"]["percent"] = _pct(best_p["fraction"] * 100)
    return out


def used_digest(used: Dict[str, list]) -> str:
    """SHA-256 over the rows actually used, as 'label,date,open,close' lines in
    label order, prices without trailing zeros."""
    h = hashlib.sha256()
    for s in sorted(used):
        for d, o, c in used[s]:
            h.update(("%s,%s,%s,%s\n" % (s, d, _strip(o), _strip(c))).encode("utf-8"))
    return h.hexdigest()


def _strip(x: Decimal) -> str:
    t = format(x, "f")
    return t.rstrip("0").rstrip(".") if "." in t else t


@_exact
def build(run: dict, inputs: Optional[List[dict]] = None, title: str = "", demonstration: str = "") -> dict:
    books: List[Book] = run["books"]
    start = _d(run["parameters"]["starting_cash_per_strategy"])
    bench = next((b for b in books if b.role == "benchmark"), None)
    first_scored = run["calendar"][WARMUP]
    out_strats = {}
    summary = []
    for b in books:
        end = b.cash
        net = end - start
        fees = sum((_d(f["fee"]) for f in b.fills), ZERO)
        gross = sum((_d(f["gross"]) for f in b.fills if f["side"] == "sell"), ZERO)
        if gross - fees != net:
            raise AssertionError("%s: gross minus fees does not equal net" % b.id)
        series = [start] + [_d(d["closing_equity"]) for d in b.days]
        dd = drawdown(series, ["start"] + [d["date"] for d in b.days])
        turnover = sum((_d(d["turnover"]) for d in b.days), ZERO)
        for i, d in enumerate(b.days):
            if bench is not None:
                rel = _d(d["closing_equity"]) - _d(bench.days[i]["closing_equity"])
                d["closing_equity_minus_benchmark"] = _m(rel)
            d["net_so_far"] = _m(_d(d["closing_equity"]) - start)
        sells = [f for f in b.fills if f["side"] == "sell"]
        row = {
            "strategy": b.id, "role": b.role, "starting_cash": _m(start), "ending_cash": _m(end),
            "net": _m(net), "fees": _m(fees), "gross_price_pnl": _m(gross),
            "orders": len(b.fills), "buy_orders": len(b.fills) - len(sells), "sell_orders": len(sells),
            "turnover": _m(turnover),
            "turnover_times_starting_cash": _pct(Fraction(turnover) / Fraction(start)),
            "entry_requests": len(b.requests),
            "requests_full": sum(1 for r in b.requests if r["outcome"] == "full"),
            "requests_partial": sum(1 for r in b.requests if r["outcome"] == "partial"),
            "requests_none": sum(1 for r in b.requests if r["outcome"] == "none"),
            "positions_held_overnight": sum(1 for f in sells if f["held_overnight"]),
            "same_day_final_liquidations": sum(1 for f in sells if f["same_day_final_liquidation"]),
            "max_drawdown_dollars": dd["largest_dollar_fall"]["amount"],
            "max_drawdown_pct": dd["largest_percent_fall"]["percent"],
            "lowest_cash_at_close": _m(min(_d(d["cash"]) for d in b.days)),
        }
        if bench is not None:
            rel = end - bench.cash
            row["net_minus_benchmark"] = _m(rel)
            row["vs_benchmark"] = ("benchmark" if b is bench else
                                   "above" if rel > 0 else "below" if rel < 0 else "tie")
        summary.append(row)
        by_symbol = {}
        for s in b.symbols:
            ss = [f for f in sells if f["symbol"] == s]
            n = sum(1 for f in b.fills if f["symbol"] == s)
            g = sum((_d(f["gross"]) for f in ss), ZERO)
            by_symbol[s] = {"orders": n, "round_trips": len(ss), "gross_price_pnl": _m(g),
                            "fees": _m(n * b.fee), "net": _m(g - n * b.fee),
                            "requests_none": sum(1 for r in b.requests if r["symbol"] == s and r["outcome"] == "none"),
                            "requests_partial": sum(1 for r in b.requests
                                                    if r["symbol"] == s and r["outcome"] == "partial")}
        out_strats[b.id] = {"role": b.role, "summary": row, "drawdown": dd, "by_symbol": by_symbol,
                            "days": b.days, "fills": b.fills, "requests": b.requests, "decisions": b.decisions}
    return {
        "schema": SCHEMA,
        "title": title,
        "demonstration_note": demonstration,
        "rules": {
            "version": RULES_VERSION, "target_rules": TARGET_RULES,
            "strategies": [{"id": s["id"], "role": s["role"], "definition": s["definition"]}
                           for s in arena.STRATEGIES if s["id"] in out_strats],
            "open_order": "exits first in label order, then entries; sale cash is available to entries at "
                          "the same open",
            "allocation": "one share at a time in repeated passes over flat stocks with a long target, in "
                          "exact label order; the first share of a stock also needs the order fee; "
                          "unaffordable shares are skipped; stop at the cap or when a pass grants nothing",
            "booking": "one order per stock for its whole allocation; nothing granted means no order and no fee",
            "top_up": "never; a partial position is held until its target goes flat",
            "retry": "a flat stock with a long target asks again at each later open",
            "final": "everything held is sold at the last scored close with the normal fee",
            "turnover": "dollars bought plus dollars sold at fill prices, fees excluded",
            "drawdown": "largest fall from the running high of the series starting cash, then each day's "
                        "closing equity (the last day after the final sale and its fees)",
            "benchmark_relative": "a strategy's figure minus buy_and_hold's on the same shared-cash rules; "
                                  "'above' needs strictly more",
        },
        "parameters": run["parameters"],
        "symbols": run["symbols"],
        "sessions": {"warmup_first": run["calendar"][0], "warmup_last": run["calendar"][WARMUP - 1],
                     "scored_first": first_scored, "scored_last": run["calendar"][-1],
                     "scored_sessions": len(run["calendar"]) - WARMUP},
        "inputs": sorted(inputs or [], key=lambda i: i["symbol"]),
        "used_rows_sha256": used_digest(run["used"]),
        "summary": summary,
        "strategies": out_strats,
        "limits": LIMITS,
    }


# ------------------------------------------------------------------- reading
def read_panel(panel_path: str) -> Tuple[Dict[str, list], str, List[dict], str]:
    tapes, start, inputs, description, _ = read_panel_with_source(panel_path)
    return tapes, start, inputs, description


def read_panel_with_source(panel_path: str) -> Tuple[Dict[str, list], str, List[dict], str, bool]:
    """Read a panel inputs.json (the kind paperarena prepare writes). Each file is
    read once and its digest must match the list when the list gives one."""
    try:
        with open(panel_path, "rb") as f:
            doc = json.loads(f.read().decode("utf-8"))
        matches = doc["matches"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise PortfolioProblem("cannot read the stock list %s: %s" % (panel_path, e))
    if not isinstance(matches, list) or not matches:
        raise PortfolioProblem("the stock list has no stocks")
    base = os.path.dirname(os.path.abspath(panel_path))
    tapes, inputs, starts, ends = {}, [], set(), set()
    for m in matches:
        try:
            sym, rel, start = m.get("symbol") or m["id"], m["csv"], m["holdout_start"]
        except (KeyError, AttributeError, TypeError):
            raise PortfolioProblem("a stock in the list lacks symbol, csv or holdout_start")
        if not isinstance(sym, str) or not sym or sym != sym.strip():
            raise PortfolioProblem("a stock label is empty or has spaces around it")
        if sym in tapes:
            raise PortfolioProblem("the label %s is listed twice" % sym)
        path = os.path.join(base, rel)
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            raise PortfolioProblem("%s: cannot read %s: %s" % (sym, rel, e))
        sha = hashlib.sha256(data).hexdigest()
        if m.get("sha256") and m["sha256"] != sha:
            raise PortfolioProblem("%s: %s is not the file the list describes (digest differs)" % (sym, rel))
        try:
            rows = read_open_close_rows(path, data)
        except DataError as e:
            raise PortfolioProblem("%s: %s" % (sym, e))
        end = m.get("end")
        if end:
            rows = [r for r in rows if r[0] <= end]
            ends.add(end)
        tapes[sym] = rows
        starts.add(start)
        inputs.append({"symbol": sym, "file": rel.replace("\\", "/"), "sha256": sha, "bytes": len(data),
                       "rows_used_through": end or (rows[-1][0] if rows else "")})
    if len(starts) != 1:
        raise PortfolioProblem("the stocks do not share one first scored day: %s" % ", ".join(sorted(starts)))
    if len(ends) > 1:
        raise PortfolioProblem("the stocks do not share one last day: %s" % ", ".join(sorted(ends)))
    return tapes, starts.pop(), inputs, str(doc.get("description", "")), doc.get("synthetic") is True


def run_panel(panel_path: str, title: str = "", demonstration: str = "", cash=DEFAULT_CASH,
              cap: int = DEFAULT_CAP, fee=DEFAULT_FEE) -> dict:
    tapes, start, inputs, description = read_panel(panel_path)
    return build(run_portfolio(tapes, start, cash, cap, fee), inputs, title or description, demonstration)


# ------------------------------------------------- single stock versus arena-1
def compare_single(panel_path: str) -> List[dict]:
    """Run every stock ALONE under the shared-cash rules and compare it, fill
    for fill and close for close, with a fresh frozen arena-1 run of the same
    file. With one stock nothing competes, so the two must agree exactly."""
    tapes, start, inputs, _ = read_panel(panel_path)
    out = []
    for info in inputs:
        sym = info["symbol"]
        doc = build(run_portfolio({sym: tapes[sym]}, start))
        last = tapes[sym][-1][0]
        rows = tapes[sym]
        rep = arena.build_report(arena.run_match(rows, start, symbol=sym))
        problems, fills, closes = [], 0, 0
        for sid in arena.ORDER:
            mine, theirs = doc["strategies"][sid], rep["entrants"][sid]
            a = [(f["date"], f["session"], f["side"], f["qty"], f["price"], f["fee"], f["cash_after"])
                 for f in mine["fills"]]
            b = [(f["date"], f["session"], f["side"], f["qty"], f["price"], f["fee"], f["cash_after"])
                 for f in theirs["fills"]]
            if a != b:
                problems.append("%s fills differ" % sid)
            fills += len(b)
            a = [(d["date"], d["closing_equity"]) for d in mine["days"]]
            b = [(p["date"], p["equity"]) for p in theirs["equity_at_closes"]]
            if a != b:
                problems.append("%s closing equity differs" % sid)
            closes += len(b)
            a = [(r["date"], r["open"]) for r in mine["requests"] if r["outcome"] == "none"]
            b = [(u["date"], u["price"]) for u in theirs["unfilled_entries"]]
            if a != b:
                problems.append("%s unfilled entries differ" % sid)
        out.append({"symbol": sym, "through": last, "fills": fills, "closes": closes, "problems": problems})
    return out


# ------------------------------------------------------------------- writing
def to_json(doc: dict) -> str:
    return json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=True) + "\n"


def _csv(header: Sequence[str], rows: Sequence[Sequence]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def summary_csv(doc: dict) -> str:
    cols = ["strategy", "role", "starting_cash", "ending_cash", "net", "fees", "gross_price_pnl",
            "net_minus_benchmark", "vs_benchmark", "orders", "turnover", "turnover_times_starting_cash",
            "entry_requests", "requests_full", "requests_partial", "requests_none",
            "positions_held_overnight", "same_day_final_liquidations", "max_drawdown_dollars",
            "max_drawdown_pct", "lowest_cash_at_close"]
    return _csv(cols, [[r.get(c, "") for c in cols] for r in doc["summary"]])


def days_csv(doc: dict) -> str:
    cols = ["strategy", "date", "opening_cash", "cash_after_exits", "cash", "position_value", "marked_equity",
            "closing_equity", "closing_equity_minus_benchmark", "net_so_far", "bought", "sold", "turnover",
            "fees", "orders", "entry_requests", "requests_short", "stocks_held", "shares_held", "final_day"]
    rows = []
    for s in doc["summary"]:
        for d in doc["strategies"][s["strategy"]]["days"]:
            extra = {"strategy": s["strategy"], "entry_requests": len(d["requests"]),
                     "requests_short": sum(1 for r in d["requests"] if r["outcome"] != "full"),
                     "stocks_held": len(d["holdings"]), "shares_held": sum(d["shares"].values()),
                     "final_day": "yes" if d["final_day"] else "no"}
            rows.append([extra.get(c, d.get(c, "")) for c in cols])
    return _csv(cols, rows)


def positions_csv(doc: dict) -> str:
    """One row per strategy, day and stock: the target that applied at that
    open, shares held at the close (before any final sale) and their value."""
    cols = ["strategy", "date", "symbol", "target_at_open", "shares_at_close", "close", "value",
            "entry_date", "entry_price", "target_for_next_open"]
    rows = []
    for s in doc["summary"]:
        st = doc["strategies"][s["strategy"]]
        closes = {(x["date"], x["symbol"]): x["close"] for x in st["decisions"]}
        for d in st["days"]:
            for sym in doc["symbols"]:
                h = d["holdings"].get(sym, {})
                rows.append([s["strategy"], d["date"], sym, d["targets"][sym], d["shares"][sym],
                             closes[(d["date"], sym)], h.get("value", "0"), h.get("entry_date", ""),
                             h.get("entry_price", ""), d["targets_for_next_open"][sym]])
    return _csv(cols, rows)


def requests_csv(doc: dict) -> str:
    cols = ["strategy", "date", "symbol", "open", "asked", "granted", "short_by", "outcome", "cost", "fee", "note"]
    return _csv(cols, [[r[c] for c in cols] for s in doc["summary"]
                       for r in doc["strategies"][s["strategy"]]["requests"]])


def fills_csv(doc: dict) -> str:
    cols = ["strategy", "date", "session", "side", "symbol", "qty", "price", "fee", "cash_after", "reason",
            "entry_date", "entry_price", "gross", "holding", "same_day_final_liquidation"]

    def cell(f, c):
        v = f.get(c, "")
        return ("yes" if v else "no") if isinstance(v, bool) else v
    return _csv(cols, [[cell(f, c) for c in cols] for s in doc["summary"]
                       for f in doc["strategies"][s["strategy"]]["fills"]])


def report_md(doc: dict) -> str:
    p, ses = doc["parameters"], doc["sessions"]
    out = ["# %s" % (doc["title"] or "Shared-cash comparison"), ""]
    if doc["demonstration_note"]:
        out += [doc["demonstration_note"], ""]
    out += ["Each strategy starts with **one $%s balance shared by %d stocks** (%s). Scored days %s to %s "
            "(%d sessions) after %d warm-up closes. Cap %d shares per stock, $%s per filled order. Rules "
            "`%s`, targets from `%s`." % (
                p["starting_cash_per_strategy"], len(doc["symbols"]), ", ".join(doc["symbols"]),
                ses["scored_first"], ses["scored_last"], ses["scored_sessions"], p["warmup_sessions"],
                p["share_cap_per_stock"], p["fee_per_filled_order"], doc["rules"]["version"],
                doc["rules"]["target_rules"]), ""]
    out += ["| Strategy | Net | Gross price P&L | Fees | Net minus buy-and-hold | Largest fall | Turnover | "
            "Requests full / partial / none |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in doc["summary"]:
        rel = "benchmark" if r.get("vs_benchmark") == "benchmark" else "%s (%s)" % (
            r.get("net_minus_benchmark", ""), r.get("vs_benchmark", ""))
        out.append("| %s | %s | %s | %s | %s | %s (%s%%) | %s | %d / %d / %d |" % (
            r["strategy"], r["net"], r["gross_price_pnl"], r["fees"], rel, r["max_drawdown_dollars"],
            r["max_drawdown_pct"], r["turnover"], r["requests_full"], r["requests_partial"], r["requests_none"]))
    out += ["", "Dollars are exact. Each row is one account; rows must not be added together.", ""]
    out += ["## Requests that got fewer than %d shares" % p["share_cap_per_stock"], ""]
    short = [r for s in doc["summary"] for r in doc["strategies"][s["strategy"]]["requests"]
             if r["outcome"] != "full"]
    if short:
        out += ["| Strategy | Date | Stock | Open | Granted | Outcome |", "|---|---|---|---:|---:|---|"]
        shown = short[:40]
        for r in shown:
            out.append("| %s | %s | %s | %s | %d of %d | %s |" % (
                r["strategy"], r["date"], r["symbol"], r["open"], r["granted"], r["asked"], r["note"]))
        if len(short) > len(shown):
            out += ["", "%d more are in `requests.csv`." % (len(short) - len(shown))]
    else:
        out.append("None: every request was filled to the cap.")
    out += ["", "## Completed positions", ""]
    for s in doc["summary"]:
        out.append("- %s: %d completed positions were held overnight or longer; %d were bought at the last "
                   "scored open and sold at that day's close." % (
                       s["strategy"], s["positions_held_overnight"], s["same_day_final_liquidations"]))
    out += ["", "## Limits", ""] + ["- " + x for x in doc["limits"]]
    out += ["", "Files beside this report: `shared-portfolio.json` (everything), `summary.csv`, `days.csv`, "
            "`positions.csv`, `requests.csv`, `fills.csv`. Used rows sha256 `%s`." % doc["used_rows_sha256"], ""]
    return "\n".join(out)


def outputs(doc: dict) -> Dict[str, str]:
    return {"shared-portfolio.json": to_json(doc), "summary.csv": summary_csv(doc), "days.csv": days_csv(doc),
            "positions.csv": positions_csv(doc), "requests.csv": requests_csv(doc), "fills.csv": fills_csv(doc),
            "report.md": report_md(doc)}


def save(doc: dict, folder: str, panel_path: Optional[str] = None) -> List[str]:
    """Write the files into a new or empty folder. Never overwrites."""
    folder = os.path.abspath(folder)
    if panel_path:
        base = os.path.dirname(os.path.abspath(panel_path))
        if os.path.normcase(folder) == os.path.normcase(base) or \
                os.path.normcase(folder).startswith(os.path.normcase(base) + os.sep):
            raise PortfolioProblem("the output folder is inside the input folder; choose another place")
    if os.path.exists(folder) and (not os.path.isdir(folder) or os.listdir(folder)):
        raise PortfolioProblem("%s already exists and is not empty; nothing was written" % folder)
    os.makedirs(folder, exist_ok=True)
    written = []
    for name, text in outputs(doc).items():
        path = os.path.join(folder, name)
        with open(path, "x", encoding="utf-8", newline="") as f:
            f.write(text)
        written.append(path)
    return written


def render_text(doc: dict) -> str:
    out = [doc["title"] or "Shared-cash comparison"]
    p = doc["parameters"]
    out.append("one $%s balance per strategy | stocks: %s | %s to %s" % (
        p["starting_cash_per_strategy"], ", ".join(doc["symbols"]), doc["sessions"]["scored_first"],
        doc["sessions"]["scored_last"]))
    head = "%-13s %12s %12s %8s %14s %12s %10s" % ("strategy", "net", "gross", "fees", "vs buy&hold",
                                                   "largest fall", "short req")
    out += ["", head, "-" * len(head)]
    for r in doc["summary"]:
        out.append("%-13s %12s %12s %8s %14s %12s %10d" % (
            r["strategy"], r["net"], r["gross_price_pnl"], r["fees"],
            "-" if r.get("vs_benchmark") == "benchmark" else r.get("net_minus_benchmark", ""),
            r["max_drawdown_dollars"], r["requests_partial"] + r["requests_none"]))
    return "\n".join(out) + "\n"


def render_ledger(doc: dict, strategy: str) -> str:
    st = doc["strategies"][strategy]
    out = ["Ledger for %s" % strategy]
    for d in st["days"]:
        out.append("%s  cash at open %s" % (d["date"], d["opening_cash"]))
        for f in d["exits"]:
            out.append("  open  sell %2d %-5s at %s, fee %s, cash %s" % (
                f["qty"], f["symbol"], f["price"], f["fee"], f["cash_after"]))
        for r in d["requests"]:
            out.append("  open  %-5s asks %d at %s: granted %d (%s)" % (
                r["symbol"], r["asked"], r["open"], r["granted"], r["note"]))
        for f in d["entries"]:
            out.append("  open  buy  %2d %-5s at %s, fee %s, cash %s" % (
                f["qty"], f["symbol"], f["price"], f["fee"], f["cash_after"]))
        held = ", ".join("%d %s worth %s" % (h["shares"], s, h["value"]) for s, h in sorted(d["holdings"].items()))
        out.append("  close cash %s, positions %s (%s), equity %s" % (
            d["cash"], d["position_value"], held or "none", d["marked_equity"]))
        for f in d["liquidation"]:
            out.append("  close sell %2d %-5s at %s, fee %s, cash %s (%s)" % (
                f["qty"], f["symbol"], f["price"], f["fee"], f["cash_after"], f["holding"]))
    s = st["summary"]
    out.append("ending cash %s | gross %s | fees %s | net %s" % (
        s["ending_cash"], s["gross_price_pnl"], s["fees"], s["net"]))
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m paperarena.shared_portfolio",
                                 description="Offline comparison where several stocks share one cash balance "
                                             "per strategy. Paper simulation only.")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="replay a stock list with one shared balance per strategy")
    r.add_argument("--panel", required=True, help="inputs.json listing the stocks")
    r.add_argument("--out", help="new or empty folder for the result files")
    r.add_argument("--title", default="")
    r.add_argument("--note", default="", help="a sentence placed at the top of the report")
    r.add_argument("--ledger", metavar="STRATEGY", help="also print the day-by-day ledger of one strategy")
    s = sub.add_parser("single", help="run each stock alone and compare it with frozen arena-1")
    s.add_argument("--panel", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "run":
            doc = run_panel(a.panel, a.title, a.note)
            sys.stdout.write(render_text(doc))
            if a.ledger:
                if a.ledger not in doc["strategies"]:
                    raise PortfolioProblem("no strategy named %s" % a.ledger)
                sys.stdout.write("\n" + render_ledger(doc, a.ledger))
            if a.out:
                for path in save(doc, a.out, a.panel):
                    print("wrote %s" % path)
            return 0
        if a.cmd == "single":
            rows = compare_single(a.panel)
            bad = 0
            for row in rows:
                ok = not row["problems"]
                bad += not ok
                print("%-6s %s  %d fills, %d closing balances%s" % (
                    row["symbol"], "same as arena-1" if ok else "DIFFERENT", row["fills"], row["closes"],
                    "" if ok else ": " + "; ".join(row["problems"])))
            print("%d of %d stocks, run alone, equal arena-1 exactly" % (len(rows) - bad, len(rows)))
            return 1 if bad else 0
    except PortfolioProblem as e:
        print("STOPPED: %s" % e, file=sys.stderr)
        return 2
    ap.print_help()
    return 2

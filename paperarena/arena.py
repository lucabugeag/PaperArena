"""Strategy arena: one benchmark and three long/flat candidates on one tape.

Frozen rules, version "arena-1". Each entrant trades its own Account.

Timing
  * WARMUP sessions (11) immediately before the holdout start only seed the
    rules. Nothing fills and no equity changes in warm-up.
  * At the last warm-up close and at every evaluation close, each candidate
    computes a target (long or flat) for the NEXT session's open, from closes
    up to and including that close.
  * At an evaluation open: target flat and shares held -> sell everything;
    target long and nothing held -> buy min(cap, what cash covers including
    the fee) whole shares; a zero fill costs nothing and is retried at the
    next open only if the target is still long then. A held position is never
    topped up.
  * At the last evaluation close every entrant sells whatever it holds at that
    close and pays the same fee. The target computed at that close is recorded
    but can never fill.

Rules
  buy_and_hold  target long from the first evaluation open onward (benchmark)
  momentum1     long iff latest close > preceding close; equal is flat
  sma5          long iff latest close > mean of the last five closes including
                the latest; equal is flat
  breakout10    long if latest close is strictly above all 10 preceding closes;
                flat if strictly below all 10; otherwise keep the previous
                target. Starts flat; first evaluated at the last warm-up close.

No look-ahead by construction: `Entrant` objects are fed one session at a time
and a rule only ever receives the closes seen so far.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal, ROUND_HALF_EVEN
from fractions import Fraction
from typing import Callable, List, Optional, Sequence

from .backtest import DataError, read_open_close_rows
from .core import Account, FeePolicy
from .money import D

SCHEMA = "paperarena.arena.report/2"
RULES_VERSION = "arena-1"
WARMUP = 11
PCT_PLACES = Decimal("0.000001")
ZERO = Decimal("0")

DEFAULT_CASH = "10000"
DEFAULT_CAP = 10
DEFAULT_FEE = "1"


# ------------------------------------------------------------------ the rules
def momentum1(closes: Sequence[Decimal], previous: bool):
    c, p = closes[-1], closes[-2]
    return c > p, "close %s %s preceding close %s" % (c, _cmp(c, p), p)


def sma5(closes: Sequence[Decimal], previous: bool):
    last5 = closes[-5:]
    total = sum(last5, ZERO)
    c = closes[-1]
    # compare 5*close with the five-close sum: exact, no division
    return 5 * c > total, "5 x close %s = %s %s five-close sum %s" % (c, 5 * c, _cmp(5 * c, total), total)


def breakout10(closes: Sequence[Decimal], previous: bool):
    c = closes[-1]
    prior = closes[-11:-1]
    hi, lo = max(prior), min(prior)
    if c > hi:
        return True, "close %s > highest of 10 preceding closes %s" % (c, hi)
    if c < lo:
        return False, "close %s < lowest of 10 preceding closes %s" % (c, lo)
    return previous, "close %s inside 10 preceding closes [%s, %s]: keep %s" % (
        c, lo, hi, "long" if previous else "flat")


def always_long(closes: Sequence[Decimal], previous: bool):
    return True, "benchmark: always long"


def _cmp(a, b) -> str:
    return ">" if a > b else ("<" if a < b else "=")


STRATEGIES = [
    {"id": "buy_and_hold", "role": "benchmark", "rule": always_long, "needs_closes": 1,
     "definition": "Target long from the first evaluation open. Buys once (retrying while unfilled) and holds "
                   "to the compulsory liquidation at the last evaluation close."},
    {"id": "momentum1", "role": "candidate", "rule": momentum1, "needs_closes": 2,
     "definition": "Long iff the latest close is strictly above the preceding close. An equal close is flat."},
    {"id": "sma5", "role": "candidate", "rule": sma5, "needs_closes": 5,
     "definition": "Long iff the latest close is strictly above the mean of the last five closes, the latest "
                   "included. Equal is flat."},
    {"id": "breakout10", "role": "candidate", "rule": breakout10, "needs_closes": 11,
     "definition": "Long when the latest close is strictly above all 10 preceding closes; flat when strictly "
                   "below all 10; otherwise keep the previous target. Starts flat and is first evaluated at "
                   "the last warm-up close (not walked forward through warm-up)."},
]
ORDER = [s["id"] for s in STRATEGIES]

ASSUMPTIONS = [
    "Paper simulation on daily open and close prints. It is not evidence of future returns.",
    "Fills are modelled at the session's open print (entries and exits) and at the last close print "
    "(compulsory liquidation). Prints are not executable quotes; there is no slippage or spread model.",
    "Every entrant has its own account and the same opens, cap and fee.",
    "The fee is charged once per filled order. A zero fill costs nothing.",
    "Whole shares only, long or flat, no borrowing or margin. Cash earns nothing.",
    "Price only: no dividends, splits or other corporate actions are applied.",
    "Exactly %d sessions immediately before the holdout start seed the rules; earlier rows are not used. "
    "There are no fills and no equity changes in warm-up." % WARMUP,
    "A target is computed at a close from closes up to that close and can only fill at the next open.",
    "The target computed at the last evaluation close never fills.",
    "Ranking uses exact ending equity after all fees. Equal equity shares a rank.",
    "Max drawdown is the largest percentage fall from the running high of the series: initial cash, then "
    "equity marked at each evaluation close, the last one after liquidation and its fee.",
    "Percentages are rounded half-even to 6 decimal places for display only; dollars are exact.",
]


# ---------------------------------------------------------------- one entrant
class Entrant:
    """One strategy with its own Account, fed one session at a time."""

    def __init__(self, spec: dict, cash, cap: int, fee, symbol: str):
        self.id = spec["id"]
        self.role = spec["role"]
        self.rule: Callable = spec["rule"]
        self.symbol = symbol
        self.cap = cap
        self.initial_cash = D(cash)
        self.account = Account(cash, fee=FeePolicy("per_order", fee))
        self.target = False          # flat until the last warm-up close says otherwise
        self.closes: List[Decimal] = []
        self.fills: List[dict] = []
        self.decisions: List[dict] = []
        self.curve: List[dict] = []
        self.unfilled: List[dict] = []
        self.liquidated = False

    # warm-up: remember the close, nothing else
    def seed(self, date: str, close: Decimal) -> None:
        self.closes.append(close)

    def decide(self, date: str) -> None:
        """Compute the target for the next open from the closes seen so far."""
        target, basis = self.rule(tuple(self.closes), self.target)
        self.target = bool(target)
        self.decisions.append({"date": date, "close": _m(self.closes[-1]),
                               "target_for_next_open": "long" if self.target else "flat", "basis": basis})

    def on_open(self, date: str, price: Decimal) -> None:
        a, sym = self.account, self.symbol
        held = a.held(sym)
        if not self.target and held > 0:
            o = a.submit_sell(sym, held, order_id="%s-exit" % date)
            a.match(o.id, [(price, None)])
            self._record(o, date, "open", "target flat: exit in full")
        elif self.target and held == 0:
            o = a.market_buy_ioc(sym, self.cap, [(price, None)], order_id="%s-entry" % date)
            if o.filled:
                self._record(o, date, "open", "target long: buy up to cap")
            else:
                self.unfilled.append({"date": date, "price": _m(price), "cash": _m(a.cash),
                                      "note": "zero fill: cash does not cover one share plus the fee; no fee"})

    def on_close(self, date: str, close: Decimal) -> None:
        self.closes.append(close)
        a = self.account
        self.curve.append({"date": date, "close": _m(close), "held": a.held(self.symbol), "cash": _m(a.cash),
                           "equity": _m(a.equity({self.symbol: close}))})
        self.decide(date)

    def liquidate(self) -> None:
        """Compulsory exit at the last close seen. Call once, after the last session."""
        if self.liquidated or not self.curve:
            return
        self.liquidated = True
        a, sym = self.account, self.symbol
        last = self.curve[-1]
        self.decisions[-1]["executable"] = False
        self.decisions[-1]["note"] = "last evaluation close: no next open, never fills"
        if a.held(sym) > 0:
            o = a.submit_sell(sym, a.held(sym), order_id="%s-liquidate" % last["date"])
            a.match(o.id, [(self.closes[-1], None)])
            self._record(o, last["date"], "close", "compulsory liquidation at the last close")
        last["equity_marked_before_liquidation"] = last["equity"]
        last["held"], last["cash"], last["equity"] = a.held(sym), _m(a.cash), _m(a.cash)
        last["after_liquidation"] = True

    def _record(self, order, date: str, session: str, reason: str) -> None:
        for ex in [e for e in self.account.executions.values() if e.order_id == order.id]:
            self.fills.append({"entrant": self.id, "date": date, "session": session, "side": ex.side,
                               "qty": ex.qty, "price": _m(ex.price), "fee": _m(ex.fee),
                               "cash_after": _m(self.account.cash), "held_after": self.account.held(self.symbol),
                               "reason": reason})

    @property
    def ending_equity(self) -> Decimal:
        return self.account.cash


# ------------------------------------------------------------------ the match
def run_match(rows: Sequence, holdout_start: str, cash=DEFAULT_CASH, cap: int = DEFAULT_CAP,
              fee=DEFAULT_FEE, symbol: str = "ASSET") -> dict:
    """Run the frozen match on validated [(date, open, close)] rows.

    Returns {"bounds", "parameters", "entrants": [Entrant...]}; see build_report.
    """
    cash, fee = D(cash), D(fee)
    if cash <= 0:
        raise ValueError("initial cash must be positive")
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
        raise ValueError("share cap must be a whole number of at least 1")
    if fee < 0:
        raise ValueError("fee cannot be negative")
    rows = [(d, D(o), D(c)) for d, o, c in rows]
    dates = [r[0] for r in rows]
    if dates != sorted(set(dates)):
        raise DataError("sessions must be unique and in chronological order")
    if holdout_start not in dates:
        later = [d for d in dates if d > holdout_start]
        hint = ("; the next session in the file is %s" % later[0]) if later else "; the file ends before it"
        raise DataError("holdout start %s is not a session in the file%s" % (holdout_start, hint))
    start = dates.index(holdout_start)
    if start < WARMUP:
        raise DataError("need %d sessions before the holdout start %s for warm-up, the file has %d"
                        % (WARMUP, holdout_start, start))
    warm, evals = rows[start - WARMUP:start], rows[start:]
    entrants = [Entrant(s, cash, cap, fee, symbol) for s in STRATEGIES]
    for e in entrants:
        for date, _open, close in warm:
            e.seed(date, close)
        e.decide(warm[-1][0])                    # target for the first evaluation open
        for date, open_, close in evals:         # one session at a time: nothing ahead is visible
            e.on_open(date, open_)
            e.on_close(date, close)
        e.liquidate()
        e.account.check_invariants()
    bounds = {
        "file_first_session": dates[0], "file_last_session": dates[-1], "file_sessions": len(rows),
        "sessions_before_warmup_not_used": start - WARMUP,
        "warmup_first_session": warm[0][0], "warmup_last_session": warm[-1][0], "warmup_sessions": len(warm),
        "holdout_start": holdout_start,
        "evaluation_first_session": evals[0][0], "evaluation_last_session": evals[-1][0],
        "evaluation_sessions": len(evals),
    }
    params = {"initial_cash": _m(cash), "share_cap_per_trade": cap, "fee_per_filled_order": _m(fee),
              "warmup_sessions": WARMUP, "symbol_label": symbol, "holdout_start": holdout_start}
    return {"bounds": bounds, "parameters": params, "entrants": entrants, "used_rows": warm + evals}


# ------------------------------------------------------------------ reporting
def _m(x: Decimal) -> str:
    """Exact decimal text, no exponent."""
    return format(D(x), "f")


def _pct(x) -> str:
    if isinstance(x, Fraction):
        x = Decimal(x.numerator) / Decimal(x.denominator)
    return format(x.quantize(PCT_PLACES, rounding=ROUND_HALF_EVEN), "f")


def max_drawdown_pct(series: Sequence[Decimal]) -> dict:
    """Largest percentage fall from the running high. series[0] is initial cash."""
    peak, peak_i = series[0], 0
    best = {"fraction": Fraction(0), "peak": series[0], "peak_index": 0, "trough": series[0], "trough_index": 0}
    for i, v in enumerate(series):
        if v > peak:
            peak, peak_i = v, i
        frac = Fraction(peak - v) / Fraction(peak)
        if frac > best["fraction"]:
            best = {"fraction": frac, "peak": peak, "peak_index": peak_i, "trough": v, "trough_index": i}
    return best


def rows_digest(rows: Sequence) -> str:
    """SHA-256 over the sessions actually used, as 'date,open,close' lines with
    prices in normalised decimal text. Independent of line endings and of
    trailing zeros in the file."""
    h = hashlib.sha256()
    for d, o, c in rows:
        h.update(("%s,%s,%s\n" % (d, _norm(o), _norm(c))).encode("ascii"))
    return h.hexdigest()


def _norm(x: Decimal) -> str:
    text = format(D(x), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def build_report(match: dict, input_info: Optional[dict] = None, engine_version: str = "") -> dict:
    entrants: List[Entrant] = match["entrants"]
    init = D(match["parameters"]["initial_cash"])
    bench = next(e for e in entrants if e.role == "benchmark")
    results = {}
    for e in entrants:
        end = e.ending_equity
        series = [init] + [D(p["equity"]) for p in e.curve]
        dd = max_drawdown_pct(series)
        labels = ["initial cash"] + [p["date"] for p in e.curve]
        fees = sum((D(f["fee"]) for f in e.fills), ZERO)
        results[e.id] = {
            "id": e.id, "role": e.role,
            "ending_equity": _m(end),
            "net_profit": _m(end - init),
            "net_return_pct": _pct(Fraction(end - init) / Fraction(init) * 100),
            "fills": len(e.fills), "fees_paid": _m(fees),
            "max_drawdown_pct": _pct(dd["fraction"] * 100),
            "max_drawdown": {"peak": _m(dd["peak"]), "peak_at": labels[dd["peak_index"]],
                             "trough": _m(dd["trough"]), "trough_at": labels[dd["trough_index"]]},
            "vs_benchmark_dollars": _m(end - bench.ending_equity),
            "vs_benchmark_pct_points": _pct(Fraction(end - bench.ending_equity) / Fraction(init) * 100),
            "vs_benchmark": ("benchmark" if e is bench else
                             "above" if end > bench.ending_equity else
                             "below" if end < bench.ending_equity else "tie"),
        }
    # rank by exact ending equity; equal equity shares a rank (1, 1, 3); display order within a tie is ORDER
    ordered = sorted(entrants, key=lambda e: (-e.ending_equity, ORDER.index(e.id)))
    board = []
    for pos, e in enumerate(ordered, start=1):
        rank = pos
        if board and D(board[-1]["ending_equity"]) == e.ending_equity:
            rank = board[-1]["rank"]
        row = dict(results[e.id], rank=rank)
        board.append(row)
    for row in board:
        row["tied_with"] = [r["id"] for r in board if r["rank"] == row["rank"] and r["id"] != row["id"]]
    leaders = [r["id"] for r in board if r["rank"] == 1]
    winners = [r["id"] for r in board if r["rank"] == 1 and r["role"] == "candidate" and r["vs_benchmark"] == "above"]
    # every candidate strictly above the benchmark, whatever its rank, in leaderboard order
    beat = [r["id"] for r in board if r["role"] == "candidate" and r["vs_benchmark"] == "above"]
    if beat:
        beat_statement = "beat buy_and_hold: %s" % ", ".join(
            "%s (+%s)" % (r["id"], r["vs_benchmark_dollars"]) for r in board if r["id"] in beat)
    else:
        beat_statement = "beat buy_and_hold: none"
    if winners:
        statement = "winner: %s" % ", ".join(winners) if len(winners) == 1 else "winners (tied): %s" % ", ".join(winners)
    else:
        statement = "winner: none (no candidate finished strictly above buy_and_hold)"
    manifest = {
        "engine": "paperarena", "engine_version": engine_version, "rules_version": RULES_VERSION,
        "parameters": match["parameters"],
        "strategies": [{"id": s["id"], "role": s["role"], "definition": s["definition"],
                        "closes_needed": s["needs_closes"]} for s in STRATEGIES],
        "execution": {
            "entry": "next open after a long target while flat; min(cap, floor((cash - fee) / open)) whole shares",
            "exit": "next open after a flat target while holding; the whole position",
            "top_up": "never while shares are held",
            "retry": "a zero-fill entry is tried again at the next open only if the target is still long",
            "final": "sell all held at the last evaluation close, same fee",
        },
        "beat_benchmark_rule": "beat_benchmark lists every candidate whose ending equity is strictly above "
                               "buy_and_hold, at any rank, in leaderboard order. A tie is not above.",
        "winner_rule": "A winner is a candidate at rank 1 whose ending equity is strictly above buy_and_hold. "
                       "Several candidates tied there are all winners. Otherwise there is none.",
        "input": input_info or {},
        "used_rows_sha256": rows_digest(match["used_rows"]),
        "date_bounds": match["bounds"],
        "assumptions": ASSUMPTIONS,
    }
    return {
        "schema": SCHEMA,
        "manifest": manifest,
        "leaderboard": board,
        "leaders": leaders,
        "winners": winners,
        "winner_statement": statement,
        "beat_benchmark": beat,
        "beat_benchmark_statement": beat_statement,
        "entrants": {e.id: {"fills": e.fills, "decisions": e.decisions, "equity_at_closes": e.curve,
                            "unfilled_entries": e.unfilled} for e in entrants},
        "fill_audit": [f for e in entrants for f in e.fills],
    }


def same_file(a: str, b: str) -> bool:
    """True if two paths name, or would name, the same file: the same resolved
    path, an existing hard link or symbolic link to it, or names that differ
    only in letter case (one file on Windows and on default macOS volumes).
    Paths differing only in case are treated as the same file on every system,
    so the answer does not depend on where the check runs."""
    import os
    try:
        if os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b):
            return True
    except OSError:
        return True                  # cannot tell: refuse rather than risk the input
    ra, rb = os.path.realpath(a), os.path.realpath(b)
    return ra == rb or os.path.normcase(ra) == os.path.normcase(rb) or ra.casefold() == rb.casefold()


def read_input(path: str):
    """Read the file ONCE. Returns (bytes, sha256 of those bytes). The rows are
    parsed from these same bytes, so the digest in the manifest describes
    exactly what was simulated even if the file changes afterwards."""
    with open(path, "rb") as f:
        data = f.read()
    return data, hashlib.sha256(data).hexdigest()


def run_file(path: str, holdout_start: str, cash=DEFAULT_CASH, cap: int = DEFAULT_CAP, fee=DEFAULT_FEE,
             symbol: str = "ASSET", engine_version: str = "") -> dict:
    import os
    data, sha = read_input(path)
    rows = read_open_close_rows(path, data)
    match = run_match(rows, holdout_start, cash, cap, fee, symbol)
    info = {"file_name": os.path.basename(path), "file_sha256": sha, "file_bytes": len(data),
            "columns_used": ["Date", "Open", "Close"]}
    return build_report(match, info, engine_version)


def report_json(report: dict) -> str:
    """Stable text: sorted keys, two-space indent, LF, trailing newline. The
    same input file and parameters give the same bytes."""
    return json.dumps(report, sort_keys=True, indent=2, ensure_ascii=True) + "\n"


def render_text(report: dict) -> str:
    m = report["manifest"]
    b, p = m["date_bounds"], m["parameters"]
    out = []
    out.append("PaperArena strategy arena (%s, engine %s)" % (m["rules_version"], m["engine_version"]))
    if m["input"]:
        out.append("input        %s  sha256 %s" % (m["input"]["file_name"], m["input"]["file_sha256"]))
    out.append("used rows    sha256 %s" % m["used_rows_sha256"])
    out.append("file         %s to %s (%d sessions, %d before warm-up not used)" % (
        b["file_first_session"], b["file_last_session"], b["file_sessions"], b["sessions_before_warmup_not_used"]))
    out.append("warm-up      %s to %s (%d sessions, no fills)" % (
        b["warmup_first_session"], b["warmup_last_session"], b["warmup_sessions"]))
    out.append("evaluation   %s to %s (%d sessions)" % (
        b["evaluation_first_session"], b["evaluation_last_session"], b["evaluation_sessions"]))
    out.append("parameters   cash %s each | cap %d shares per trade | fee %s per filled order" % (
        p["initial_cash"], p["share_cap_per_trade"], p["fee_per_filled_order"]))
    out.append("")
    out.append("Leaderboard (ranked by exact ending equity after fees)")
    head = "%-4s %-13s %-10s %14s %11s %6s %8s %10s %14s %12s" % (
        "rank", "entrant", "role", "ending equity", "net ret %", "fills", "fees", "max DD %", "vs B&H $", "vs B&H pp")
    out.append(head)
    out.append("-" * len(head))
    for r in report["leaderboard"]:
        tie = "=" if r["tied_with"] else " "
        out.append("%-4s %-13s %-10s %14s %11s %6d %8s %10s %14s %12s" % (
            "%d%s" % (r["rank"], tie), r["id"], r["role"], r["ending_equity"], _short(r["net_return_pct"]),
            r["fills"], r["fees_paid"], _short(r["max_drawdown_pct"]),
            "-" if r["role"] == "benchmark" else r["vs_benchmark_dollars"],
            "-" if r["role"] == "benchmark" else _short(r["vs_benchmark_pct_points"])))
    if any(r["tied_with"] for r in report["leaderboard"]):
        out.append("(= marks entrants tied on ending equity)")
    out.append(report["winner_statement"])
    out.append(report["beat_benchmark_statement"])
    out.append("")
    out.append("Fill audit")
    head = "%-13s %-10s %-7s %-4s %4s %12s %8s %14s  %s" % (
        "entrant", "date", "session", "side", "qty", "price", "fee", "cash after", "reason")
    out.append(head)
    out.append("-" * len(head))
    for f in report["fill_audit"]:
        out.append("%-13s %-10s %-7s %-4s %4d %12s %8s %14s  %s" % (
            f["entrant"], f["date"], f["session"], f["side"], f["qty"], f["price"], f["fee"], f["cash_after"],
            f["reason"]))
    if not report["fill_audit"]:
        out.append("(no fills)")
    for eid in ORDER:
        for u in report["entrants"][eid]["unfilled_entries"]:
            out.append("unfilled: %s %s open %s, cash %s: %s" % (eid, u["date"], u["price"], u["cash"], u["note"]))
    out.append("")
    out.append("Assumptions")
    for a in m["assumptions"]:
        out.append("- " + a)
    return "\n".join(out) + "\n"


def _short(pct_text: str) -> str:
    return format(Decimal(pct_text).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN), "f")

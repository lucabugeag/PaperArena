"""Deterministic daily replays that drive the real Account engine.

Timing is fixed: a signal is computed at a close from closes up to that day,
and it can only fill at the NEXT session's open. Nothing reads ahead.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, List, Optional, Sequence

from .core import Account, FeePolicy, BUY, SELL
from .metrics import max_drawdown, sma
from .money import D

ZERO = Decimal("0")


@dataclass
class Bar:
    open_bid: Decimal    # executable price for sells at the open
    open_ask: Decimal    # executable price for buys at the open
    close: Decimal       # closing trade, used for signals only
    close_mark: Decimal  # closing bid (or close) used to mark equity

    @staticmethod
    def quotes(open_bid, open_ask, close, close_bid) -> "Bar":
        return Bar(D(open_bid), D(open_ask), D(close), D(close_bid))

    @staticmethod
    def prints(open_, close) -> "Bar":
        """Daily open/close prints used as modelled fills (not executable quotes)."""
        return Bar(D(open_), D(open_), D(close), D(close))


@dataclass
class Fill:
    day: str
    when: str      # 'open' or 'close'
    symbol: str
    side: str
    qty: int
    price: Decimal
    fee: Decimal
    reason: str
    cash_after: Decimal
    held_after: int


@dataclass
class ReplayResult:
    rows: List[dict] = field(default_factory=list)       # one per day
    fills: List[Fill] = field(default_factory=list)
    signals: List[dict] = field(default_factory=list)
    start_cash: Decimal = ZERO
    final_cash: Decimal = ZERO
    final_equity: Decimal = ZERO
    holdings: Dict[str, int] = field(default_factory=dict)
    fees: Decimal = ZERO
    half_spread_cost: Decimal = ZERO    # vs the contemporaneous open midpoint
    account: Optional[Account] = None

    @property
    def pnl(self) -> Decimal:
        return self.final_equity - self.start_cash

    @property
    def return_pct(self) -> Decimal:
        return self.pnl / self.start_cash * 100

    def drawdown(self) -> dict:
        return max_drawdown([self.start_cash] + [r["equity"] for r in self.rows])


def run_close_momentum(days: Sequence, symbols: Sequence[str], start_cash, max_qty: int,
                       fee: FeePolicy, liquidate_at_final_close: bool = False) -> ReplayResult:
    """Close-to-close rule, long or flat per symbol.

    At each close (from the second close on):
      flat and close > previous close  -> request up to max_qty at the next open
      held and close < previous close  -> sell the whole holding at the next open
      equal close                      -> no signal
    At a common open: all exits first, then entries in `symbols` order. Buys
    fill at the open ask, sells at the open bid; sale proceeds are spendable at
    once. Buys are capped by max_qty and by cash including the fee; a zero fill
    costs nothing; positions are never topped up. A signal at the last close
    cannot fill. Optionally liquidate what is held at the final close mark.

    days: [(label, {symbol: Bar})]
    """
    acct = Account(start_cash, fee=fee, settlement="immediate")
    res = ReplayResult(start_cash=D(start_cash), account=acct)
    pending: Dict[str, str] = {}
    pending_reason: Dict[str, str] = {}
    prev_close: Dict[str, Decimal] = {}
    n = len(days)
    for i, (label, bars) in enumerate(days):
        day_fills: List[Fill] = []

        def record(order, when, reason):
            for ex in [e for e in acct.executions.values() if e.order_id == order.id]:
                f = Fill(label, when, ex.symbol, ex.side, ex.qty, ex.price, ex.fee, reason,
                         acct.cash, acct.held(ex.symbol))
                day_fills.append(f)
                res.fills.append(f)
                if when == "open":
                    b = bars[ex.symbol]
                    mid = (b.open_bid + b.open_ask) / 2
                    res.half_spread_cost += abs(ex.price - mid) * ex.qty

        # ---- open: exits before entries, entries in symbol order
        for sym in symbols:
            if pending.get(sym) == "exit" and acct.held(sym) > 0:
                o = acct.submit_sell(sym, acct.held(sym), order_id="%s-%s-exit" % (label, sym))
                acct.match(o.id, [(bars[sym].open_bid, None)])
                record(o, "open", pending_reason[sym])
        for sym in symbols:
            if pending.get(sym) == "entry" and acct.held(sym) == 0:
                o = acct.market_buy_ioc(sym, max_qty, [(bars[sym].open_ask, None)],
                                        order_id="%s-%s-entry" % (label, sym))
                if o.filled:
                    record(o, "open", pending_reason[sym])
                else:
                    res.signals.append({"day": label, "symbol": sym, "signal": "entry",
                                        "outcome": "zero fill: cash could not cover one share plus fee; no fee"})
        pending = {}
        pending_reason = {}

        # ---- close: signals for the next open
        last = (i == n - 1)
        for sym in symbols:
            c = bars[sym].close
            if sym in prev_close:
                sig = None
                if acct.held(sym) == 0 and c > prev_close[sym]:
                    sig = "entry"
                elif acct.held(sym) > 0 and c < prev_close[sym]:
                    sig = "exit"
                if sig:
                    why = "%s close %s %s previous close %s" % (
                        label, c, ">" if sig == "entry" else "<", prev_close[sym])
                    if last:
                        res.signals.append({"day": label, "symbol": sym, "signal": sig,
                                            "outcome": "not executed: no next open"})
                    else:
                        pending[sym] = sig
                        pending_reason[sym] = why
                        res.signals.append({"day": label, "symbol": sym, "signal": sig,
                                            "outcome": "fills at next open", "reason": why})
            prev_close[sym] = c

        if last and liquidate_at_final_close:
            for sym in symbols:
                if acct.held(sym) > 0:
                    o = acct.submit_sell(sym, acct.held(sym), order_id="%s-%s-liquidate" % (label, sym))
                    acct.match(o.id, [(bars[sym].close_mark, None)])
                    record(o, "close", "final-close liquidation")

        marks = {sym: bars[sym].close_mark for sym in symbols}
        res.rows.append({"day": label, "fills": day_fills, "cash": acct.cash,
                         "held": {sym: acct.held(sym) for sym in symbols},
                         "equity": acct.equity(marks)})
    res.final_cash = acct.cash
    res.final_equity = res.rows[-1]["equity"]
    res.holdings = {sym: acct.held(sym) for sym in symbols}
    res.fees = acct.fees_total
    return res


def run_buy_and_hold(days: Sequence, symbol: str, qty: int, start_cash, fee: FeePolicy) -> ReplayResult:
    """Matched comparator: buy `qty` at the first open ask, sell at the last close mark."""
    acct = Account(start_cash, fee=fee)
    res = ReplayResult(start_cash=D(start_cash), account=acct)
    for i, (label, bars) in enumerate(days):
        b = bars[symbol]
        if i == 0:
            o = acct.market_buy_ioc(symbol, qty, [(b.open_ask, None)], order_id="bh-buy")
            if o.filled:
                ex = list(acct.executions.values())[-1]
                res.fills.append(Fill(label, "open", symbol, BUY, ex.qty, ex.price, ex.fee, "buy and hold entry",
                                      acct.cash, acct.held(symbol)))
            else:
                res.signals.append({"day": label, "symbol": symbol, "signal": "entry",
                                    "outcome": "zero fill: cash could not cover one share plus fee; no fee"})
        if i == len(days) - 1 and acct.held(symbol):
            o = acct.submit_sell(symbol, acct.held(symbol), order_id="bh-sell")
            ex = acct.match(o.id, [(b.close_mark, None)])[0]
            res.fills.append(Fill(label, "close", symbol, SELL, ex.qty, ex.price, ex.fee, "buy and hold exit",
                                  acct.cash, acct.held(symbol)))
        res.rows.append({"day": label, "cash": acct.cash, "held": {symbol: acct.held(symbol)},
                         "equity": acct.equity({symbol: b.close_mark})})
    res.final_cash = acct.cash
    res.final_equity = res.rows[-1]["equity"]
    res.holdings = {symbol: acct.held(symbol)}
    res.fees = acct.fees_total
    return res


def run_sma_crossover(rows: Sequence, window: int, first_test_date: str, fee: FeePolicy,
                      start_cash="1000", symbol: str = "AAPL") -> dict:
    """One share, long or flat, per video-notes/exercises/sma-holdout/protocol.md.

    rows: [(date, open, close)], with at least `window` rows before first_test_date
    for warm-up. Buy signal: yesterday's close <= yesterday's SMA and today's
    close > today's SMA. Sell signal: the mirror image. Equality triggers
    nothing. Fill at the next session's open inside the test period; a signal
    on the last day is ignored; a remaining share is liquidated at the last close.
    """
    dates = [r[0] for r in rows]
    opens = [D(r[1]) for r in rows]
    closes = [D(r[2]) for r in rows]
    start = dates.index(first_test_date)
    if start < window:
        raise ValueError("need %d warm-up sessions before %s" % (window, first_test_date))
    end = len(rows) - 1
    acct = Account(start_cash, fee=fee)
    signals, fills, trades = [], [], []
    pending = None
    entry = None

    def avg(i):
        return sma(closes[: i + 1], window)

    for i in range(start, end + 1):
        if pending:
            kind, sig_date = pending
            pending = None
            filled = True
            if kind == BUY:
                o = acct.market_buy_ioc(symbol, 1, [(opens[i], None)], order_id="buy-" + dates[i])
                filled = o.filled == 1
                if filled:
                    entry = (dates[i], opens[i], sig_date)
                else:
                    signals.append({"date": dates[i], "type": BUY, "prev_close": None, "prev_sma": None,
                                    "close": None, "sma": None,
                                    "outcome": "zero fill at the open: cash could not cover one share plus fee"})
            else:
                o = acct.submit_sell(symbol, 1, order_id="sell-" + dates[i])
                acct.match(o.id, [(opens[i], None)])
                trades.append({"buy_date": entry[0], "buy_price": entry[1], "buy_signal": entry[2],
                               "sell_date": dates[i], "sell_price": opens[i], "sell_signal": sig_date,
                               "exit": "next open"})
                entry = None
            if filled:
                fills.append((kind, dates[i], opens[i]))
        s0, s1 = avg(i - 1), avg(i)
        buy = closes[i - 1] <= s0 and closes[i] > s1
        sell = closes[i - 1] >= s0 and closes[i] < s1
        held = acct.held(symbol) > 0
        for kind, flag in ((BUY, buy), (SELL, sell)):
            if not flag:
                continue
            acted = (kind == BUY and not held) or (kind == SELL and held)
            if i == end:
                outcome = "ignored: would fill outside the period"
            elif acted:
                outcome = "fills next open"
                pending = (kind, dates[i])
            else:
                outcome = "ignored: already long" if kind == BUY else "ignored: flat"
            signals.append({"date": dates[i], "type": kind, "prev_close": closes[i - 1], "prev_sma": s0,
                            "close": closes[i], "sma": s1, "outcome": outcome})
    if acct.held(symbol):
        o = acct.submit_sell(symbol, 1, order_id="liquidate-" + dates[end])
        acct.match(o.id, [(closes[end], None)])
        fills.append((SELL, dates[end], closes[end]))
        trades.append({"buy_date": entry[0], "buy_price": entry[1], "buy_signal": entry[2],
                       "sell_date": dates[end], "sell_price": closes[end], "sell_signal": None,
                       "exit": "final-close liquidation"})
    per_fill = fee.amount
    for t in trades:
        t["gross"] = t["sell_price"] - t["buy_price"]
        t["net"] = t["gross"] - 2 * per_fill
    gross = sum((t["gross"] for t in trades), ZERO)
    net = acct.cash - D(start_cash)
    return {"trades": trades, "signals": signals, "fills": fills, "gross": gross, "fees": acct.fees_total,
            "net": net, "net_per_trade": (net / len(trades)) if trades else None, "account": acct}


class DataError(ValueError):
    """Input data that must not reach a strategy. Nothing is repaired silently."""


_PLAIN = re.compile(r"^[0-9]+(\.[0-9]+)?$")


def _price(text, what: str, where: str) -> Decimal:
    if text is None or not _PLAIN.match(str(text).strip()):
        raise DataError("%s: %s %r is not a plain positive decimal number" % (where, what, text))
    try:
        value = D(text if text is not None else "")
    except (ValueError, TypeError):
        raise DataError("%s: %s %r is not a finite decimal number" % (where, what, text))
    if value <= 0:
        raise DataError("%s: %s %s must be positive" % (where, what, value))
    return value


def _read_dicts(path: str, columns: Sequence[str], data: Optional[bytes] = None) -> list:
    """Rows of a CSV file. If `data` is given it is parsed in place of the file
    (and `path` is only used in messages), so a caller can hash and parse the
    very same bytes."""
    import io
    if data is None:
        f = open(path, newline="", encoding="utf-8-sig")
    else:
        try:
            f = io.StringIO(data.decode("utf-8-sig"), newline="")
        except UnicodeDecodeError as exc:
            raise DataError("%s: not UTF-8 text (%s)" % (path, exc))
    with f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise DataError("%s: empty file" % path)
        missing = [c for c in columns if c not in reader.fieldnames]
        if missing:
            raise DataError("%s: missing column(s) %s" % (path, ", ".join(missing)))
        rows = []
        for n, row in enumerate(reader, start=2):
            if any(row.get(c) is None or not str(row[c]).strip() for c in columns):
                raise DataError("%s line %d: missing value" % (path, n))
            rows.append((n, {c: str(row[c]).strip() for c in columns}))
    if not rows:
        raise DataError("%s: no data rows" % path)
    return rows


def read_open_close_rows(path: str, data: Optional[bytes] = None) -> list:
    """Validated [(date, open, close)] with Decimal prices.

    Refused (DataError): empty file, missing columns or values, a date that is
    not YYYY-MM-DD, a non-finite or non-positive price, two rows for one date
    that disagree, and dates out of chronological order. An exact duplicate
    row is collapsed to one (it carries no new information).
    """
    import datetime
    out, seen = [], {}
    for n, r in _read_dicts(path, ("Date", "Open", "Close"), data):
        where = "%s line %d" % (path, n)
        try:
            if len(r["Date"]) != 10 or r["Date"][4] != "-" or r["Date"][7] != "-":
                raise ValueError
            datetime.date.fromisoformat(r["Date"])
        except ValueError:
            raise DataError("%s: date %r is not YYYY-MM-DD" % (where, r["Date"]))
        row = (r["Date"], _price(r["Open"], "open", where), _price(r["Close"], "close", where))
        if row[0] in seen:
            if seen[row[0]] == row[1:]:
                continue                      # identical duplicate: keep one
            raise DataError("%s: conflicting rows for %s (%s/%s vs %s/%s); request the source"
                            % (where, row[0], seen[row[0]][0], seen[row[0]][1], row[1], row[2]))
        if out and row[0] < out[-1][0]:
            raise DataError("%s: %s comes after %s; sessions must be in chronological order"
                            % (where, row[0], out[-1][0]))
        seen[row[0]] = row[1:]
        out.append(row)
    return out


def load_open_close_csv(path: str, symbol: str = "AAPL") -> list:
    """Read Date,Open,Close rows as [(date, {symbol: Bar.prints})]. Prices are
    taken as text, so no float ever touches them. See read_open_close_rows for
    what is refused."""
    return [(d, {symbol: Bar.prints(o, c)}) for d, o, c in read_open_close_rows(path)]


def load_rows_csv(path: str) -> list:
    return read_open_close_rows(path)


def load_quote_tape_csv(path: str) -> list:
    """Read Day,Symbol,OpenBid,OpenAsk,Close,CloseBid rows as [(day, {symbol: Bar})].

    Refused (DataError): empty file, bad prices, an open bid above the open
    ask, two rows for one day and symbol that disagree (never overwritten), a
    day whose rows are split around another day, and days that do not all
    quote the same symbols. An exact duplicate row is collapsed.
    """
    days: list = []
    index: dict = {}
    raw: dict = {}
    for n, r in _read_dicts(path, ("Day", "Symbol", "OpenBid", "OpenAsk", "Close", "CloseBid")):
        where = "%s line %d" % (path, n)
        vals = tuple(_price(r[c], c, where) for c in ("OpenBid", "OpenAsk", "Close", "CloseBid"))
        if vals[0] > vals[1]:
            raise DataError("%s: open bid %s is above open ask %s" % (where, vals[0], vals[1]))
        key = (r["Day"], r["Symbol"])
        if key in raw:
            if raw[key] == vals:
                continue
            raise DataError("%s: conflicting quotes for %s %s; request the source" % (where, r["Day"], r["Symbol"]))
        if r["Day"] not in index:
            index[r["Day"]] = {}
            days.append((r["Day"], index[r["Day"]]))
        elif days[-1][0] != r["Day"]:
            raise DataError("%s: rows for %s are split around %s; days must be contiguous and in order"
                            % (where, r["Day"], days[-1][0]))
        raw[key] = vals
        index[r["Day"]][r["Symbol"]] = Bar(*vals)
    symbols = set(days[0][1])
    for day, bars in days:
        if set(bars) != symbols:
            raise DataError("%s: day %s quotes %s but day %s quotes %s"
                            % (path, day, sorted(bars), days[0][0], sorted(symbols)))
    return days

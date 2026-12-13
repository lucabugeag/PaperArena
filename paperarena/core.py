"""Account engine: cash, holdings, orders, reservations, fees, fills, settlement.

Policies are explicit and per account (or per order where noted). They are
teaching-model policies, not statements about how any broker behaves.

Long only, whole shares, no margin.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from .money import D, floor_shares, s

BUY = "buy"
SELL = "sell"
ZERO = Decimal("0")


class EngineError(Exception):
    """An operation that would break the ledger's rules. Nothing is changed."""


class StaleQuoteError(EngineError):
    """A stale or missing quote was offered for execution."""


@dataclass(frozen=True)
class FeePolicy:
    """Fee unit for an order.

    per_order      one fee per order, charged on its first fill only
    per_execution  one fee for every execution (every price level filled)
    none           no fee
    """
    unit: str = "none"
    amount: Decimal = ZERO

    def __post_init__(self):
        if self.unit not in ("per_order", "per_execution", "none"):
            raise ValueError("unknown fee unit %r" % self.unit)
        object.__setattr__(self, "amount", D(self.amount))
        if self.amount < 0:
            raise ValueError("fee cannot be negative")

    def to_dict(self):
        return {"unit": self.unit, "amount": s(self.amount)}

    @staticmethod
    def from_dict(d):
        return FeePolicy(d["unit"], D(d["amount"]))


@dataclass
class Order:
    id: str
    symbol: str
    side: str
    requested: int
    admitted: int
    limit: Optional[Decimal]
    fee: FeePolicy
    tif: str = "gtc"            # 'gtc' or 'day'
    filled: int = 0
    status: str = "open"        # open | filled | canceled | expired | rejected
    fee_charged: bool = False   # per_order fee already taken
    fees_paid: Decimal = ZERO
    cancel_requested: bool = False

    @property
    def remaining(self) -> int:
        return self.admitted - self.filled if self.status == "open" else 0

    def to_dict(self):
        return {
            "id": self.id, "symbol": self.symbol, "side": self.side,
            "requested": self.requested, "admitted": self.admitted,
            "limit": None if self.limit is None else s(self.limit),
            "fee": self.fee.to_dict(), "tif": self.tif, "filled": self.filled,
            "status": self.status, "fee_charged": self.fee_charged,
            "fees_paid": s(self.fees_paid), "cancel_requested": self.cancel_requested,
        }

    @staticmethod
    def from_dict(d):
        return Order(
            id=d["id"], symbol=d["symbol"], side=d["side"], requested=d["requested"],
            admitted=d["admitted"], limit=None if d["limit"] is None else D(d["limit"]),
            fee=FeePolicy.from_dict(d["fee"]), tif=d["tif"], filled=d["filled"],
            status=d["status"], fee_charged=d["fee_charged"], fees_paid=D(d["fees_paid"]),
            cancel_requested=d["cancel_requested"],
        )


@dataclass
class Execution:
    id: str
    order_id: str
    symbol: str
    side: str
    qty: int
    price: Decimal
    fee: Decimal
    unsettled: bool = False     # sale proceeds still waiting for settle()

    def to_dict(self):
        return {"id": self.id, "order_id": self.order_id, "symbol": self.symbol,
                "side": self.side, "qty": self.qty, "price": s(self.price), "fee": s(self.fee),
                "unsettled": self.unsettled}

    @staticmethod
    def from_dict(d):
        return Execution(d["id"], d["order_id"], d["symbol"], d["side"], d["qty"],
                         D(d["price"]), D(d["fee"]), bool(d.get("unsettled", False)))


Level = Tuple[object, Optional[int]]  # (price, displayed size or None for "full size available")


class Account:
    """One shared cash pool, long-only whole-share holdings, and its orders.

    settlement='immediate'  sale proceeds are spendable at once
    settlement='deferred'   net sale proceeds go to `unsettled`; they count toward
                            equity but only `settle()` makes them spendable
    """

    def __init__(self, cash, fee: Optional[FeePolicy] = None, settlement: str = "immediate",
                 positions: Optional[Dict[str, int]] = None):
        if settlement not in ("immediate", "deferred"):
            raise ValueError("settlement must be 'immediate' or 'deferred'")
        self.settled: Decimal = D(cash)
        if self.settled < 0:
            raise EngineError("starting cash cannot be negative (no margin)")
        self.unsettled: Decimal = ZERO
        self.default_fee: FeePolicy = fee or FeePolicy()
        self.settlement = settlement
        self.positions: Dict[str, int] = dict(positions or {})
        for sym, qty in self.positions.items():
            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 0:
                raise EngineError("holdings must be whole, non-negative share counts (long only)")
        self.orders: Dict[str, Order] = {}
        self.executions: Dict[str, Execution] = {}
        self.receivables: Dict[str, Decimal] = {}
        self.fees_total: Decimal = ZERO
        self.external_flows: List[Tuple[str, Decimal]] = []
        self.halted: set = set()
        self._auto = 0

    # ------------------------------------------------------------------ views
    @property
    def cash(self) -> Decimal:
        """Ledger cash: settled plus unsettled. Reservations do NOT reduce it."""
        return self.settled + self.unsettled

    def held(self, symbol: str) -> int:
        return self.positions.get(symbol, 0)

    def reservation(self, order: Order) -> Decimal:
        """Cash set aside for an open limit buy: remaining x limit, plus fees.

        per_order      the one fee, until the first fill
        per_execution  one fee for EVERY remaining share (the worst case: each
                       share fills in its own execution), so no sequence of
                       fills can ever need more than was reserved
        """
        if order.side != BUY or order.status != "open" or order.limit is None:
            return ZERO
        r = order.limit * order.remaining
        if order.fee.unit == "per_order" and not order.fee_charged and order.remaining > 0:
            r += order.fee.amount
        elif order.fee.unit == "per_execution":
            r += order.fee.amount * order.remaining
        return r

    @property
    def reserved(self) -> Decimal:
        return sum((self.reservation(o) for o in self.orders.values()), ZERO)

    @property
    def available(self) -> Decimal:
        """Spendable cash: settled minus reservations. Adding `reserved` to
        `cash` would double count, because reserved cash is still in `cash`."""
        return self.settled - self.reserved

    def open_orders(self, symbol: Optional[str] = None) -> List[Order]:
        return [o for o in self.orders.values()
                if o.status == "open" and (symbol is None or o.symbol == symbol)]

    def open_quantity(self, symbol: str, side: Optional[str] = None) -> int:
        return sum(o.remaining for o in self.open_orders(symbol) if side is None or o.side == side)

    def sellable(self, symbol: str) -> int:
        return self.held(symbol) - self.open_quantity(symbol, SELL)

    # ---------------------------------------------------------------- helpers
    def _new_id(self, prefix: str) -> str:
        self._auto += 1
        return "%s-%d" % (prefix, self._auto)

    def _check_new_order(self, order_id: Optional[str], qty: int) -> str:
        if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
            raise EngineError("quantity must be a whole number of shares, at least 1")
        oid = order_id or self._new_id("ord")
        if oid in self.orders:
            raise EngineError("order id %r already exists" % oid)
        return oid

    def _order(self, order_id: str) -> Order:
        if order_id not in self.orders:
            raise EngineError("unknown order %r" % order_id)
        return self.orders[order_id]

    # ----------------------------------------------------------------- orders
    def submit_limit_buy(self, symbol: str, qty: int, limit, order_id: Optional[str] = None,
                         fee: Optional[FeePolicy] = None, tif: str = "gtc") -> Order:
        """Admit a limit buy. Reserve limit x qty plus the fee from spendable
        cash. Quantity is clipped ONCE on arrival to what can be reserved and
        is never increased later. Zero admitted quantity means 'rejected'."""
        oid = self._check_new_order(order_id, qty)
        limit = D(limit)
        if limit <= 0:
            raise EngineError("limit must be positive")
        fee = fee or self.default_fee
        if fee.unit == "per_execution":
            can = floor_shares(self.available, limit + fee.amount)
        else:
            can = floor_shares(self.available - (fee.amount if fee.unit == "per_order" else ZERO), limit)
        admitted = max(0, min(qty, can))
        order = Order(oid, symbol, BUY, qty, admitted, limit, fee, tif)
        if admitted < 1:
            order.status = "rejected"
        self.orders[oid] = order
        return order

    def submit_sell(self, symbol: str, qty: int, limit=None, order_id: Optional[str] = None,
                    fee: Optional[FeePolicy] = None, tif: str = "gtc") -> Order:
        """Admit a sell (market if limit is None). Long only: clipped to shares
        held that are not already offered by another open sell."""
        oid = self._check_new_order(order_id, qty)
        lim = None if limit is None else D(limit)
        admitted = max(0, min(qty, self.sellable(symbol)))
        order = Order(oid, symbol, SELL, qty, admitted, lim, fee or self.default_fee, tif)
        if admitted < 1:
            order.status = "rejected"
        self.orders[oid] = order
        return order

    def request_cancel(self, order_id: str) -> None:
        """A cancel REQUEST changes nothing by itself: the order can still fill
        until the acknowledgment arrives."""
        self._order(order_id).cancel_requested = True

    def ack_cancel(self, order_id: str) -> int:
        """Cancel acknowledgment: closes whatever is still unfilled and releases
        its reservation. Returns the quantity canceled (0 if already done)."""
        order = self._order(order_id)
        if order.status != "open":
            return 0
        canceled = order.remaining
        order.status = "canceled" if order.filled < order.admitted else "filled"
        return canceled

    def expire_day_orders(self) -> List[str]:
        """End of session: open day orders expire. Unfilled shares stay owned
        and exposed; expiry removes only the order."""
        out = []
        for o in self.orders.values():
            if o.status == "open" and o.tif == "day":
                o.status = "expired"
                out.append(o.id)
        return out

    # ------------------------------------------------------------------ fills
    def _fee_due(self, order: Order) -> Decimal:
        if order.fee.unit == "per_order":
            return ZERO if order.fee_charged else order.fee.amount
        if order.fee.unit == "per_execution":
            return order.fee.amount
        return ZERO

    def fill(self, order_id: str, qty: int, price, exec_id: Optional[str] = None) -> Execution:
        """Book one execution. Validates everything first; on error nothing changes."""
        order = self._order(order_id)
        price = D(price)
        if order.status != "open":
            raise EngineError("order %s is %s; it cannot fill" % (order_id, order.status))
        if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
            raise EngineError("fill quantity must be a positive whole number")
        if qty > order.remaining:
            raise EngineError("fill of %d exceeds remaining %d on %s" % (qty, order.remaining, order_id))
        if price <= 0:
            raise EngineError("fill price must be positive")
        if order.limit is not None:
            if order.side == BUY and price > order.limit:
                raise EngineError("buy fill %s above limit %s" % (price, order.limit))
            if order.side == SELL and price < order.limit:
                raise EngineError("sell fill %s below limit %s" % (price, order.limit))
        eid = exec_id or self._new_id("exe")
        if eid in self.executions:
            raise EngineError("execution id %r already booked" % eid)
        fee = self._fee_due(order)
        gross = price * qty
        if order.side == BUY:
            own = self.available + self.reservation(order)   # settled cash not reserved by OTHER orders
            if gross + fee > own:
                raise EngineError("buy needs %s but only %s is free of other orders' reservations (no margin)"
                                  % (gross + fee, own))
            self.settled -= gross + fee
            self.positions[order.symbol] = self.held(order.symbol) + qty
        else:
            if qty > self.held(order.symbol):
                raise EngineError("cannot sell %d %s; only %d held (long only)" % (qty, order.symbol, self.held(order.symbol)))
            net = gross - fee
            if net < 0 and (self.settlement == "deferred" or -net > self.available):
                raise EngineError("sell fee exceeds proceeds and free cash")
            if self.settlement == "deferred":
                self.unsettled += net
            else:
                self.settled += net
            self.positions[order.symbol] = self.held(order.symbol) - qty
        order.filled += qty
        if fee > 0:
            order.fee_charged = True
            order.fees_paid += fee
            self.fees_total += fee
        elif order.fee.unit == "per_order":
            order.fee_charged = True
        if order.filled == order.admitted:
            order.status = "filled"
        ex = Execution(eid, order.id, order.symbol, order.side, qty, price, fee,
                       unsettled=(order.side == SELL and self.settlement == "deferred"))
        self.executions[eid] = ex
        return ex

    @staticmethod
    def _levels(levels: Sequence[Level]) -> List[Tuple[Decimal, Optional[int]]]:
        out = []
        for price, size in levels:
            if size is not None and (not isinstance(size, int) or size < 0):
                raise EngineError("displayed size must be a whole number or None")
            out.append((D(price), size))
        return out

    def match(self, order_id: str, levels: Sequence[Level], fresh: bool = True) -> List[Execution]:
        """Execute an open order against DISPLAYED depth only, best price first.

        Sells hit bids (highest first); buys lift asks (lowest first). Limits
        are honoured. Whatever the depth cannot fill stays pending. A stale
        quote or a halted symbol can never produce a fill.
        """
        order = self._order(order_id)
        if not fresh:
            raise StaleQuoteError("stale quotes are for flagged indicative marks only, never fills")
        if order.symbol in self.halted:
            raise EngineError("%s is halted; no execution" % order.symbol)
        if order.status != "open":
            return []
        lv = self._levels(levels)
        lv.sort(key=lambda x: x[0], reverse=(order.side == SELL))
        done = []
        for price, size in lv:
            if order.status != "open":
                break
            if order.limit is not None:
                if order.side == SELL and price < order.limit:
                    break
                if order.side == BUY and price > order.limit:
                    break
            q = order.remaining if size is None else min(order.remaining, size)
            if q >= 1:
                done.append(self.fill(order.id, q, price))
        return done

    def market_buy_ioc(self, symbol: str, max_qty: int, asks: Sequence[Level],
                       order_id: Optional[str] = None, fee: Optional[FeePolicy] = None,
                       fresh: bool = True) -> Order:
        """Immediate-or-cancel market buy at displayed asks, lowest first.

        Size is capped by max_qty, by displayed depth and by what spendable
        cash covers INCLUDING the fee. The unfilled remainder is canceled at
        once (never topped up). Zero fill means no fee and status 'rejected'.
        """
        oid = self._check_new_order(order_id, max_qty)
        if not fresh:
            raise StaleQuoteError("stale quotes cannot fill a market buy")
        if symbol in self.halted:
            raise EngineError("%s is halted; no execution" % symbol)
        order = Order(oid, symbol, BUY, max_qty, max_qty, None, fee or self.default_fee, "ioc")
        self.orders[oid] = order
        for price, size in sorted(self._levels(asks), key=lambda x: x[0]):
            if order.status != "open":
                break
            afford = floor_shares(self.available - self._fee_due(order), price)
            q = min(order.remaining, afford) if size is None else min(order.remaining, afford, size)
            if q >= 1:
                self.fill(oid, q, price)
            if afford < 1:
                break
        if order.status == "open":
            order.status = "canceled" if order.filled else "rejected"
        return order

    def correct_fill(self, exec_id: str, new_price) -> Decimal:
        """Official price correction of a booked execution. Quantity and fee do
        not change. Returns the cash adjustment (positive = cash returned)."""
        if exec_id not in self.executions:
            raise EngineError("unknown execution %r" % exec_id)
        ex = self.executions[exec_id]
        new_price = D(new_price)
        if new_price <= 0:
            raise EngineError("corrected price must be positive")
        delta = (new_price - ex.price) * ex.qty
        adj = -delta if ex.side == BUY else delta
        if ex.side == SELL and ex.unsettled:
            # proceeds have not settled: the correction stays unsettled too
            if self.unsettled + adj < 0:
                raise EngineError("correction would make unsettled proceeds negative")
            self.unsettled += adj
        else:
            if adj < 0 and -adj > self.available:
                raise EngineError("correction needs %s but only %s is unreserved" % (-adj, self.available))
            self.settled += adj
        ex.price = new_price
        return adj

    # ------------------------------------------------- cash and corporate events
    def settle(self) -> Decimal:
        moved = self.unsettled
        self.settled += moved
        self.unsettled = ZERO
        for ex in self.executions.values():
            ex.unsettled = False
        return moved

    def deposit(self, amount, note: str = "deposit") -> None:
        """External cash flow. Recorded separately so it is never counted as gain."""
        amount = D(amount)
        if amount < 0 and -amount > self.available:
            raise EngineError("withdrawal of %s exceeds unreserved settled cash %s" % (-amount, self.available))
        self.settled += amount
        self.external_flows.append((note, amount))

    def dividend_entitle(self, symbol: str, per_share) -> Decimal:
        """Ex-date boundary: fix the entitlement on shares held NOW and book a
        receivable. Later sales do not reduce it."""
        amount = D(per_share) * self.held(symbol)
        if amount:
            self.receivables[symbol] = self.receivables.get(symbol, ZERO) + amount
        return amount

    def dividend_pay(self, symbol: str) -> Decimal:
        amount = self.receivables.pop(symbol, ZERO)
        self.settled += amount
        return amount

    def split(self, symbol: str, numerator: int, denominator: int = 1) -> int:
        """Share split (2-for-1 is numerator=2). Holdings are multiplied; cash is
        untouched. Refused if it would create a fractional share or if orders
        in the symbol are open (they must be canceled and re-entered)."""
        if numerator < 1 or denominator < 1:
            raise EngineError("split ratio must be positive")
        if self.open_orders(symbol):
            raise EngineError("cancel open %s orders before applying a split" % symbol)
        new = self.held(symbol) * numerator
        if new % denominator:
            raise EngineError("split would create a fractional share; not supported")
        self.positions[symbol] = new // denominator
        return self.positions[symbol]

    # -------------------------------------------------------------- valuation
    def valuation(self, marks: Optional[dict] = None, stale: Sequence[str] = ()) -> dict:
        """Mark holdings at caller-supplied prices (a MARK, not an execution).

        status: 'certified'   every held symbol has a fresh mark
                'indicative'  at least one mark is flagged stale
                'unavailable' a held symbol has no mark: equity is None and
                              nothing is imputed; `known_minimum` values the
                              unmarked shares at zero.
        """
        marks = marks or {}
        stock = ZERO
        missing = []
        used_stale = []
        for sym, qty in sorted(self.positions.items()):
            if qty == 0:
                continue
            if sym not in marks or marks[sym] is None:
                missing.append(sym)
                continue
            stock += D(marks[sym]) * qty
            if sym in stale:
                used_stale.append(sym)
        recv = sum(self.receivables.values(), ZERO)
        base = self.cash + recv + stock
        status = "unavailable" if missing else ("indicative" if used_stale else "certified")
        return {
            "cash": self.cash, "receivables": recv, "stock_value": stock,
            "equity": None if missing else base, "known_minimum": base,
            "status": status, "missing_marks": missing, "stale_marks": used_stale,
        }

    def equity(self, marks: Optional[dict] = None) -> Decimal:
        v = self.valuation(marks)
        if v["equity"] is None:
            raise EngineError("no mark for %s; equity is unavailable (nothing imputed)" % ", ".join(v["missing_marks"]))
        return v["equity"]

    # ------------------------------------------------------------ persistence
    def to_dict(self) -> dict:
        return {
            "settled": s(self.settled), "unsettled": s(self.unsettled),
            "default_fee": self.default_fee.to_dict(), "settlement": self.settlement,
            "positions": dict(sorted(self.positions.items())),
            "orders": [o.to_dict() for o in self.orders.values()],
            "executions": [e.to_dict() for e in self.executions.values()],
            "receivables": {k: s(v) for k, v in sorted(self.receivables.items())},
            "fees_total": s(self.fees_total),
            "external_flows": [[n, s(a)] for n, a in self.external_flows],
            "halted": sorted(self.halted), "auto": self._auto,
        }

    @staticmethod
    def from_dict(d: dict) -> "Account":
        a = Account(D(d["settled"]), FeePolicy.from_dict(d["default_fee"]), d["settlement"])
        a.unsettled = D(d["unsettled"])
        a.positions = dict(d["positions"])
        a.orders = {o["id"]: Order.from_dict(o) for o in d["orders"]}
        a.executions = {e["id"]: Execution.from_dict(e) for e in d["executions"]}
        a.receivables = {k: D(v) for k, v in d["receivables"].items()}
        a.fees_total = D(d["fees_total"])
        a.external_flows = [(n, D(v)) for n, v in d["external_flows"]]
        a.halted = set(d["halted"])
        a._auto = d["auto"]
        return a

    def restore(self, snapshot: dict) -> None:
        """Put this same object back to a `to_dict()` snapshot (all-or-nothing events)."""
        self.__dict__.update(Account.from_dict(snapshot).__dict__)

    def check_invariants(self) -> None:
        """No negative cash, no negative buying power, no negative holdings."""
        if self.settled < 0 or self.unsettled < 0:
            raise EngineError("negative cash")
        if self.available < 0:
            raise EngineError("reservations exceed settled cash")
        if any(q < 0 for q in self.positions.values()):
            raise EngineError("negative holding")

    def summary(self) -> dict:
        """Small comparable view used by reconciliation."""
        return {
            "settled": s(self.settled), "unsettled": s(self.unsettled),
            "positions": {k: v for k, v in sorted(self.positions.items()) if v},
            "open_orders": {o.id: o.remaining for o in self.open_orders()},
            "fees_total": s(self.fees_total),
        }

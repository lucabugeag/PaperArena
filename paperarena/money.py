"""Exact decimal money. Floats are refused so binary rounding never enters a ledger."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_FLOOR


def _finite(d: Decimal) -> Decimal:
    if not d.is_finite():
        raise ValueError("money must be finite, not %s" % d)
    return d


def D(value) -> Decimal:
    """Convert an int, str or Decimal to Decimal. Floats and bools are rejected."""
    if isinstance(value, Decimal):
        return _finite(value)
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("money must be given as str, int or Decimal, not %r" % type(value).__name__)
    if isinstance(value, (int, str)):
        try:
            d = Decimal(str(value).strip())
        except InvalidOperation:
            raise ValueError("not a decimal number: %r" % (value,))
        return _finite(d)
    raise TypeError("cannot convert %r to Decimal" % type(value).__name__)


def floor_shares(amount: Decimal, price: Decimal) -> int:
    """Largest whole number of shares that `amount` buys at `price` (0 if none)."""
    if price <= 0:
        raise ValueError("price must be positive")
    if amount <= 0:
        return 0
    return int((amount / price).to_integral_value(rounding=ROUND_FLOOR))


def s(value: Decimal) -> str:
    """Canonical string for storage (no exponent, trailing zeros kept as given)."""
    return format(value, "f")

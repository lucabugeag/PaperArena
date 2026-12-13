"""Two-asset momentum replay on the seven-day synthetic tape."""
import os
import unittest
from decimal import Decimal as Dec

import paperarena
from paperarena import FeePolicy
from paperarena.backtest import load_quote_tape_csv, run_close_momentum

PACKAGE_DIR = os.path.dirname(paperarena.__file__)
FIX = os.path.join(PACKAGE_DIR, "fixtures")


class TwoAssetSevenDayReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_close_momentum(load_quote_tape_csv(os.path.join(FIX, "two-asset-tape.csv")),
                                   ["A", "B"], "1000", 8, FeePolicy("per_order", "0.60"))

    def test_daily_cash_holdings_equity(self):
        got = [(x["day"], str(x["cash"]), x["held"]["A"], x["held"]["B"], str(x["equity"])) for x in self.r.rows]
        self.assertEqual(got, [
            ("D1", "1000", 0, 0, "1000"),
            ("D2", "1000", 0, 0, "1000"),
            ("D3", "2.80", 8, 7, "982.05"),
            ("D4", "558.20", 0, 7, "963.85"),
            ("D5", "376.80", 8, 0, "952.40"),
            ("D6", "61.20", 8, 5, "923.55"),
            ("D7", "611.80", 0, 5, "911.30"),
        ])

    def test_fills_in_order_exits_before_entries_then_A_before_B(self):
        got = [(f.day, f.side, f.qty, f.symbol, str(f.price)) for f in self.r.fills]
        self.assertEqual(got, [
            ("D3", "buy", 8, "A", "72.00"), ("D3", "buy", 7, "B", "60.00"),
            ("D4", "sell", 8, "A", "69.50"),
            ("D5", "sell", 7, "B", "57.00"), ("D5", "buy", 8, "A", "72.40"),
            ("D6", "buy", 5, "B", "63.00"),
            ("D7", "sell", 8, "A", "68.90"),
        ])

    def test_totals(self):
        r = self.r
        self.assertEqual(r.final_equity, Dec("911.30"))
        self.assertEqual(r.pnl, Dec("-88.70"))
        self.assertEqual(r.fees, Dec("4.20"))
        self.assertEqual(r.half_spread_cost, Dec("3.50"))
        dd = r.drawdown()
        self.assertEqual((dd["dollars"], dd["pct"], dd["recovery_index"]), (Dec("88.70"), Dec("8.87"), None))
        self.assertEqual(r.holdings, {"A": 0, "B": 5})                  # no terminal liquidation

    def test_last_close_signal_cannot_fill(self):
        last = [s for s in self.r.signals if s["day"] == "D7"]
        self.assertEqual(last, [{"day": "D7", "symbol": "A", "signal": "entry",
                                 "outcome": "not executed: no next open"}])


if __name__ == "__main__":
    unittest.main()

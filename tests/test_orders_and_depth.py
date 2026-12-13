"""Order book, fee unit, stale quote and depth cases."""
import unittest
from decimal import Decimal as Dec

from paperarena import Account, FeePolicy, EngineError, StaleQuoteError

BOOK = [("29.95", 12), ("29.90", 18), ("29.75", 40)]


def vwap(execs):
    return sum(e.price * e.qty for e in execs) / sum(e.qty for e in execs)


class SellSweep(unittest.TestCase):
    def test_market_sell_sweeps_three_levels_one_order_fee(self):
        a = Account("0", fee=FeePolicy("per_order", "0.75"))
        a.positions["S"] = 50
        o = a.submit_sell("S", 50)
        ex = a.match(o.id, BOOK)
        self.assertEqual([(e.qty, str(e.price)) for e in ex], [(12, "29.95"), (18, "29.90"), (20, "29.75")])
        self.assertEqual(vwap(ex), Dec("29.852"))
        self.assertEqual(a.cash, Dec("1491.85"))
        self.assertEqual(a.fees_total, Dec("0.75"))
        self.assertEqual((a.held("S"), o.status), (0, "filled"))

    def test_stop_limit_fills_30_then_day_order_expires_leaving_exposure(self):
        a = Account("0", fee=FeePolicy("per_order", "0.75"))
        a.positions["S"] = 50
        o = a.submit_sell("S", 50, limit="29.90", tif="day")
        ex = a.match(o.id, BOOK)
        self.assertEqual(sum(e.qty for e in ex), 30)
        self.assertEqual(a.cash, Dec("896.85"))
        self.assertEqual(o.remaining, 20)
        self.assertEqual(a.expire_day_orders(), [o.id])
        self.assertEqual((a.open_quantity("S"), a.held("S")), (0, 20))   # order gone, shares still owned
        self.assertEqual(a.equity({"S": "28.00"}), Dec("1456.85"))


class BuySweepFeeUnits(unittest.TestCase):
    ASKS = [("15.10", 4), ("15.30", 6)]

    def test_one_fee_per_order(self):
        a = Account("1000", fee=FeePolicy("per_order", "0.80"))
        o = a.market_buy_ioc("T", 10, self.ASKS)
        self.assertEqual(o.filled, 10)
        self.assertEqual(1000 - a.cash, Dec("153.00"))
        self.assertEqual(vwap(list(a.executions.values())), Dec("15.22"))

    def test_fee_per_execution(self):
        a = Account("1000", fee=FeePolicy("per_execution", "0.80"))
        a.market_buy_ioc("T", 10, self.ASKS)
        self.assertEqual(1000 - a.cash, Dec("153.80"))
        self.assertEqual(a.fees_total, Dec("1.60"))

    def test_insufficient_depth_fills_what_is_shown_only(self):
        a = Account("1000", fee=FeePolicy("per_order", "0.80"))
        o = a.market_buy_ioc("T", 25, self.ASKS)
        self.assertEqual((o.filled, o.status), (10, "canceled"))       # no invented fills

    def test_zero_fill_costs_nothing(self):
        a = Account("10", fee=FeePolicy("per_order", "0.80"))
        o = a.market_buy_ioc("T", 10, self.ASKS)
        self.assertEqual((o.filled, o.status, a.cash, a.fees_total), (0, "rejected", Dec("10"), Dec("0")))

    def test_buy_is_capped_by_cash_including_fee(self):
        a = Account("600", fee=FeePolicy("per_order", "0.50"))
        o = a.market_buy_ioc("C", 42, [("25.40", None)])
        self.assertEqual(o.filled, 23)
        self.assertEqual(a.cash, Dec("15.30"))


class StaleAndMissingQuotes(unittest.TestCase):
    def r_account(self):
        a = Account("100.10", fee=FeePolicy("per_order", "1"))
        a.positions["R"] = 5
        return a

    def test_stale_bid_marks_but_never_fills(self):
        a = self.r_account()
        v = a.valuation({"R": "19.50"}, stale=["R"])
        self.assertEqual((v["equity"], v["status"]), (Dec("197.60"), "indicative"))
        o = a.submit_sell("R", 5)
        with self.assertRaises(StaleQuoteError):
            a.match(o.id, [("19.50", None)], fresh=False)
        self.assertEqual((a.held("R"), a.cash, o.remaining), (5, Dec("100.10"), 5))

    def test_fresh_bid_for_two_leaves_three_pending(self):
        a = self.r_account()
        o = a.submit_sell("R", 5)
        a.match(o.id, [("19.30", 2)])
        self.assertEqual((a.cash, a.held("R"), o.remaining), (Dec("137.70"), 3, 3))
        a.match(o.id, [])                               # nothing else displayed: no exit, no second fee
        self.assertEqual((a.cash, a.fees_total), (Dec("137.70"), Dec("1")))

    def test_top_of_book_mark_is_not_liquidation_value(self):
        a = Account("50", fee=FeePolicy("per_order", "1"))
        a.positions["Z"] = 7
        self.assertEqual(a.equity({"Z": "10.00"}), Dec("120.00"))      # reporting mark at best fresh bid
        o = a.submit_sell("Z", 7)
        ex = a.match(o.id, [("10.00", 2), ("9.80", 3)])
        self.assertEqual(sum(e.qty for e in ex), 5)
        self.assertEqual((a.cash, a.held("Z"), o.remaining), (Dec("98.40"), 2, 2))
        v = a.valuation({})                             # no quotes remain: nothing imputed
        self.assertEqual((v["equity"], v["status"], v["known_minimum"]), (None, "unavailable", Dec("98.40")))
        with self.assertRaises(EngineError):
            a.equity({})


class Guards(unittest.TestCase):
    def test_long_only_and_no_margin(self):
        a = Account("100")
        self.assertEqual(a.submit_sell("Q", 1).status, "rejected")
        o = a.submit_limit_buy("Q", 10, "20")
        self.assertEqual(o.admitted, 5)
        with self.assertRaises(EngineError):
            a.fill(o.id, 6, "20")
        with self.assertRaises(EngineError):
            a.fill(o.id, 1, "20.01")                    # above the limit
        with self.assertRaises(EngineError):
            Account("-1")

    def test_second_sell_cannot_offer_the_same_shares(self):
        a = Account("0")
        a.positions["Q"] = 4
        a.submit_sell("Q", 3)
        self.assertEqual(a.submit_sell("Q", 3).admitted, 1)

    def test_floats_are_refused(self):
        with self.assertRaises(TypeError):
            Account(1000.0)
        a = Account("100")
        with self.assertRaises(TypeError):
            a.submit_limit_buy("Q", 1, 19.99)

    def test_halted_symbol_cannot_execute_locally(self):
        a = Account("0")
        a.positions["Q"] = 2
        o = a.submit_sell("Q", 2)
        a.halted.add("Q")
        with self.assertRaises(EngineError):
            a.match(o.id, [("10", 2)])
        self.assertEqual(a.held("Q"), 2)


if __name__ == "__main__":
    unittest.main()

"""Shared-cash examples with competing orders."""
import unittest
from decimal import Decimal as Dec

from paperarena import Account, FeePolicy


def row(a):
    return (str(a.cash), str(a.reserved), str(a.available))


class BuyingWithOpenOrders(unittest.TestCase):
    def test_ledger_after_each_event(self):
        a = Account("1000", fee=FeePolicy("per_order", "1"))
        oa = a.submit_limit_buy("A", 14, "40", order_id="A1")
        self.assertEqual(oa.admitted, 14)
        self.assertEqual(row(a), ("1000", "561", "439"))

        ob = a.submit_limit_buy("B", 20, "30", order_id="B1")
        self.assertEqual(ob.admitted, 14)            # clipped once: 15 would need 451 > 439
        self.assertEqual(row(a), ("1000", "982", "18"))

        a.fill("A1", 6, "39.50")
        self.assertEqual((a.held("A"), a.held("B")), (6, 0))
        self.assertEqual(row(a), ("762.00", "741", "21.00"))

        a.fill("B1", 14, "29.80")
        self.assertEqual((a.held("A"), a.held("B")), (6, 14))
        self.assertEqual(row(a), ("343.80", "320", "23.80"))

        self.assertEqual(a.ack_cancel("A1"), 8)
        self.assertEqual(row(a), ("343.80", "0", "343.80"))   # cancel frees buying power, creates no cash
        self.assertEqual(ob.admitted, 14)            # never auto-upsized

        v = a.valuation({"A": "38.90", "B": "30.10"})
        self.assertEqual(v["stock_value"], Dec("654.80"))
        self.assertEqual(v["equity"], Dec("998.60"))
        self.assertEqual(v["equity"] - 1000, Dec("-1.40"))
        self.assertEqual(a.fees_total, Dec("2"))

    def test_reserved_cash_is_inside_cash(self):
        a = Account("1000", fee=FeePolicy("per_order", "1"))
        a.submit_limit_buy("A", 14, "40")
        a.submit_limit_buy("B", 20, "30")
        self.assertEqual(a.equity({}), Dec("1000"))           # not 1982
        self.assertEqual(a.cash, a.available + a.reserved)

    def test_zero_admission_is_rejected_without_fee(self):
        a = Account("10", fee=FeePolicy("per_order", "1"))
        o = a.submit_limit_buy("A", 5, "40")
        self.assertEqual((o.status, o.admitted), ("rejected", 0))
        self.assertEqual((a.cash, a.reserved, a.fees_total), (Dec("10"), Dec("0"), Dec("0")))


class SettlementAndCancelRequest(unittest.TestCase):
    MARKS = {"X": "18.25", "Y": "12.05"}

    def view(self, a):
        return (str(a.settled), str(a.unsettled), str(a.reserved), str(a.available), a.held("X"), a.held("Y"))

    def test_ledger(self):
        a = Account("23", fee=FeePolicy("per_order", "0.80"), settlement="deferred")
        a.positions.update({"X": 9, "Y": 4})
        self.assertEqual(a.equity(self.MARKS), Dec("235.45"))

        s = a.submit_sell("X", 5, order_id="SX")
        a.match("SX", [("18.60", None)])
        self.assertEqual(self.view(a), ("23", "92.20", "0", "23", 4, 4))

        b = a.submit_limit_buy("Y", 6, "12.10", order_id="BY")
        self.assertEqual(b.admitted, 1)              # unsettled proceeds cannot fund it
        a.request_cancel("BY")
        self.assertEqual(self.view(a), ("23", "92.20", "12.90", "10.10", 4, 4))

        a.fill("BY", 1, "11.95")                     # fills before the acknowledgment
        self.assertEqual(a.ack_cancel("BY"), 0)      # nothing left to cancel
        self.assertEqual(self.view(a), ("10.25", "92.20", "0", "10.25", 4, 5))

        before = a.equity(self.MARKS)
        a.settle()
        self.assertEqual(self.view(a), ("102.45", "0", "0", "102.45", 4, 5))
        self.assertEqual(a.equity(self.MARKS), before)        # settlement leaves equity unchanged
        self.assertEqual(a.equity(self.MARKS), Dec("235.70"))
        self.assertEqual(a.equity(self.MARKS) - Dec("235.45"), Dec("0.25"))

    def test_cancel_request_alone_does_not_stop_a_fill(self):
        a = Account("100", fee=FeePolicy("per_order", "0.80"))
        a.submit_limit_buy("Y", 1, "12.10", order_id="BY")
        a.request_cancel("BY")
        a.fill("BY", 1, "11.95")
        self.assertEqual(a.held("Y"), 1)
        self.assertEqual(a.cash, Dec("87.25"))


if __name__ == "__main__":
    unittest.main()

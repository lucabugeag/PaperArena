"""Return, drawdown, position sizing and corporate action examples."""
import unittest
from decimal import Decimal as Dec
from fractions import Fraction as F

from paperarena import Account, FeePolicy, EngineError
from paperarena import metrics as m


class RiskSizingAndGap(unittest.TestCase):
    def test_57_shares_and_overnight_gap(self):
        z = m.max_shares_for_risk("5000", "48", "40.00", "39.20", "1")
        self.assertEqual((z["shares"], z["planned_loss"], z["cash_after_entry"], z["binding"]),
                         (57, Dec("47.60"), Dec("2719.00"), "risk"))
        a = Account("5000", fee=FeePolicy("per_order", "1"))
        a.market_buy_ioc("G", z["shares"], [("40.00", None)])
        self.assertEqual(a.cash, Dec("2719.00"))
        o = a.submit_sell("G", 57)                      # triggered stop-market: first executable bid
        a.match(o.id, [("38.60", None)])
        self.assertEqual(a.cash, Dec("4918.20"))
        self.assertEqual(5000 - a.cash, Dec("81.80"))

    def test_unfilled_limit_buy_has_no_fill_and_no_fee(self):
        a = Account("5000", fee=FeePolicy("per_order", "1"))
        o = a.submit_limit_buy("G", 57, "39.98")
        self.assertEqual(a.match(o.id, [("40.00", None)]), [])          # ask never at or below the limit
        self.assertEqual((a.cash, a.fees_total, a.held("G")), (Dec("5000"), Dec("0"), 0))

    def test_cash_bound_23_shares_and_stop_gap(self):
        z = m.max_shares_for_risk("600", "31", "25.40", "24.70", "0.50")
        self.assertEqual((z["shares"], z["by_risk"], z["binding"], z["planned_loss"], z["cash_after_entry"]),
                         (23, 42, "cash", Dec("17.10"), Dec("15.30")))
        a = Account("600", fee=FeePolicy("per_order", "0.50"))
        a.market_buy_ioc("C", 23, [("25.40", None)])
        o = a.submit_sell("C", 23)
        a.match(o.id, [("24.44", None)])
        self.assertEqual(a.cash, Dec("576.92"))
        self.assertEqual(a.cash - 600, Dec("-23.08"))
        self.assertEqual(Dec("23.08") - z["planned_loss"], Dec("5.98"))  # loss exceeded plan by


class TradeSamples(unittest.TestCase):
    def test_six_trades_fees_and_benchmark(self):
        t = m.trade_stats(["7", "-11", "5", "8", "-9", "4"], round_trip_fee="1")
        self.assertEqual([str(x) for x in t["net"]], ["6", "-12", "4", "7", "-10", "3"])
        self.assertEqual(t["gross_win_rate"], F(4, 6))
        self.assertEqual(t["total_net"], Dec("-2"))
        self.assertEqual(t["net_ev"], F(-1, 3))
        self.assertEqual(t["breakeven_round_trip_fee"], F(4, 6))
        curve = [Dec("1000")]
        for x in t["net"]:
            curve.append(curve[-1] + x)
        self.assertEqual(curve[-1], Dec("998"))
        dd = m.max_drawdown(curve)
        self.assertEqual((dd["peak"], dd["trough"], dd["dollars"]), (Dec("1006"), Dec("994"), Dec("12")))
        self.assertEqual(round(dd["pct"], 2), Dec("1.19"))
        self.assertEqual(Dec("1002.50") - curve[-1], Dec("4.50"))

    def test_drawdown_uses_running_high(self):
        dd = m.max_drawdown(["500", "530", "506", "522", "503", "531"])
        self.assertEqual((dd["peak"], dd["trough"], dd["dollars"], dd["recovery_index"]),
                         (Dec("530"), Dec("503"), Dec("27"), 5))       # recovery at observation six
        self.assertEqual(round(dd["pct"], 2), Dec("5.09"))
        self.assertEqual(dd["dollars"] / dd["peak"], Dec(27) / Dec(530))

    def test_five_trade_sample(self):
        t = m.trade_stats(["12.40", "9.50", "-6.40", "4.50", "-23.08"])   # already net
        self.assertEqual((t["gross_wins"], t["trades"], t["total_net"]), (3, 5, Dec("-3.08")))
        self.assertEqual(t["net_ev"], F(Dec("-0.616")))

    def test_expected_value_exercise(self):
        t = m.trade_stats(["1.00"] * 8 + ["2.50"] * 4 + ["-1.60"] * 6 + ["-2.80"] * 2, round_trip_fee="0.20")
        self.assertEqual((t["gross_win_rate"], t["avg_gross_win"], t["avg_gross_loss"]), (F(3, 5), F(3, 2), F(19, 10)))
        self.assertEqual((t["gross_ev"], t["net_ev"]), (F(7, 50), F(-3, 50)))
        self.assertEqual(t["breakeven_win_rate"], F(21, 34))
        self.assertEqual(t["breakeven_round_trip_fee"], F(7, 50))
        self.assertEqual((t["total_gross"] - t["total_fees"]) / 20, Dec("-0.06"))


class FlowsAndSelection(unittest.TestCase):
    def test_deposit_twr_and_dollar_gain(self):
        p = m.time_weighted_return("1000", [{"end_before_flow": "1100", "flow": "900"}, {"end_before_flow": "1900"}])
        self.assertEqual((p["twr"], p["net_dollar_gain"], p["ending_value"]), (F(45, 1000), Dec("0"), Dec("1900")))
        b = m.time_weighted_return("1000", [{"end_before_flow": "1050", "flow": "900"}, {"end_before_flow": "1950"}])
        self.assertEqual((b["twr"], b["ending_value"], b["net_dollar_gain"]), (F(5, 100), Dec("1950"), Dec("50")))

    def test_same_deposits_can_reverse_the_ranking(self):
        s = m.time_weighted_return("100", [{"end_before_flow": "120", "flow": "180"}, {"end_before_flow": "270"}])
        b = m.time_weighted_return("100", [{"end_before_flow": "100", "flow": "180"}, {"end_before_flow": "280"}])
        self.assertEqual((s["twr"], s["ending_value"]), (F(8, 100), Dec("270")))
        self.assertEqual((b["twr"], b["ending_value"]), (F(0), Dec("280")))
        self.assertTrue(s["twr"] > b["twr"] and s["ending_value"] < b["ending_value"])

    def test_twr_is_linked_not_an_arithmetic_mean(self):
        s = m.time_weighted_return("100", [{"end_before_flow": "120"}, {"end_before_flow": "108"}])
        self.assertEqual(s["twr"], F(8, 100))            # not (20 - 10) / 2 = 5

    def test_deposit_is_recorded_as_a_flow_not_a_gain(self):
        a = Account("1000")
        a.deposit("900")
        self.assertEqual(a.cash, Dec("1900"))
        self.assertEqual(a.external_flows, [("deposit", Dec("900"))])

    def test_survivorship(self):
        self.assertEqual(m.equal_weight_return(["40", "-10", "-100"]), F(-70, 3))
        self.assertEqual(m.equal_weight_return(["40", "-10"]), F(15))
        self.assertEqual(m.equal_weight_return(["40", "-10"]) - m.equal_weight_return(["40", "-10", "-100"]), F(115, 3))

    def test_label_cutoff_and_publication_time(self):
        self.assertEqual(m.last_usable_feature_session(100, 5), 95)
        # sessions: 0 = Thu May 8, 1 = Fri May 9, 2 = Mon May 12; filing at 16:20 Thursday, after the close
        self.assertEqual(m.first_use_of_publication(0, before_close=False),
                         {"decision_session": 1, "execution_session": 2})

    def test_frozen_validation_and_untouched_test(self):
        p = m.compound("100", ["3", "-2", "1"], "0.20")[-1]
        q = m.compound("100", ["2", "1", "-0.5"], "0.20")[-1]
        self.assertEqual((p, q), (Dec("101.3427072"), Dec("101.8960992")))
        self.assertTrue(q > p)                           # Q selected before the test
        qt = m.compound("100", ["-2.0", "1.2", "0.1"], "0.20")
        bt = m.compound("100", ["-0.4", "0.3", "0.2"])
        self.assertEqual((qt[-1], bt[-1]), (Dec("98.679222"), Dec("100.0985976")))
        self.assertEqual(bt[-1] - qt[-1], Dec("1.4193756"))
        dd = m.max_drawdown(qt)
        self.assertEqual((dd["dollars"], dd["pct"]), (Dec("2.200"), Dec("2.200")))

    def test_sma_two_ways(self):
        closes = ["100.53", "100.75", "101.50", "103.01", "101.87", "101.03", "101.12", "101.17", "102.26",
                  "102.52", "104.58", "105.97", "105.80", "105.92", "105.91", "106.72", "106.13", "105.67",
                  "105.19", "107.68", "109.56"]
        prev = m.sma(closes[:-1], 20)
        last = m.sma(closes, 20)
        self.assertEqual((prev, last), (Dec("103.7665"), Dec("104.218")))
        self.assertEqual(prev + (Dec("109.56") - Dec("100.53")) / 20, last)


class CorporateActions(unittest.TestCase):
    def test_dividend_entitlement_receivable_and_payment(self):
        a = Account("100", fee=FeePolicy("per_order", "0.50"), positions={"Q": 10})
        self.assertEqual(a.equity({"Q": "20"}), Dec("300"))
        self.assertEqual(a.dividend_entitle("Q", "0.60"), Dec("6.00"))
        v = a.valuation({"Q": "19.40"})
        self.assertEqual((v["cash"], v["receivables"], v["stock_value"], v["equity"]),
                         (Dec("100"), Dec("6.00"), Dec("194.00"), Dec("300.00")))
        o = a.submit_sell("Q", 4)
        a.match(o.id, [("19.40", None)])
        v = a.valuation({"Q": "19.40"})
        self.assertEqual((v["cash"], v["receivables"], v["stock_value"], v["equity"]),
                         (Dec("177.10"), Dec("6.00"), Dec("116.40"), Dec("299.50")))
        self.assertEqual(a.dividend_pay("Q"), Dec("6.00"))               # all 10 entitled shares, not 6
        v = a.valuation({"Q": "19.40"})
        self.assertEqual((v["cash"], v["receivables"], v["equity"]), (Dec("183.10"), Dec("0"), Dec("299.50")))
        self.assertEqual(Dec("6.00") - a.held("Q") * Dec("0.60"), Dec("2.40"))   # pay-date-holdings error

    def test_two_for_one_split_keeps_value(self):
        a = Account("0", positions={"H": 100})
        self.assertEqual(a.equity({"H": "50"}), Dec("5000"))
        self.assertEqual(a.split("H", 2), 200)
        self.assertEqual(a.equity({"H": "25"}), Dec("5000"))
        self.assertEqual(a.cash, Dec("0"))
        # ignoring the split: 100 shares marked at the raw $25 print shows a false $2,500 loss
        ignored = Account("0", positions={"H": 100})
        self.assertEqual(ignored.equity({"H": "25"}) - 5000, Dec("-2500"))

    def test_split_limits(self):
        a = Account("0", positions={"H": 3})
        with self.assertRaises(EngineError):
            a.split("H", 1, 2)                          # would leave a fractional share
        a.submit_sell("H", 1)
        with self.assertRaises(EngineError):
            a.split("H", 2)                             # open orders must be canceled first


if __name__ == "__main__":
    unittest.main()

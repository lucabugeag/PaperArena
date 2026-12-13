"""Shared-cash accounting keeps every digit: amounts longer than Decimal's ordinary 28 significant digits.

The reference here is exact rational arithmetic (fractions.Fraction) replayed from the saved fill records and the
input prices, independent of the simulator's own running totals.
"""
import csv
import decimal
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from decimal import Decimal
from fractions import Fraction

from paperarena import arena
from paperarena import portfolio_run as pr
from paperarena import saved_compare as sc
from paperarena import saved_runs as sr
from paperarena import shared_portfolio as sp

from tests.portfolio_fixtures import panel

LONG = "6001.13000000000000000000000000000000001"     # 39 significant digits
JUST_ABOVE = "9999." + "0" * 34 + "1"
JUST_BELOW = "9998." + "9" * 35
WARM = [("6000", "6000")] * 11


def F(text):
    return Fraction(Decimal(str(text)))


def replay(doc, name, prices):
    """Cash, shares and closing equity as fractions from the fill records; asserts every saved figure equals them."""
    case = unittest.TestCase()
    book = doc["strategies"][name]
    start = F(doc["parameters"]["starting_cash_per_strategy"])
    cash, shares, fees, gross, entry = start, {}, Fraction(0), Fraction(0), {}
    fills = iter(book["fills"])
    pending = next(fills, None)
    for day in book["days"]:
        case.assertEqual(F(day["opening_cash"]), cash)
        for session in ("open", "close"):
            while pending and pending["date"] == day["date"] and pending["session"] == session:
                f, pending = pending, next(fills, None)
                amount, fee = f["qty"] * F(f["price"]), F(f["fee"])
                case.assertEqual(F(f["price"]), F(prices[f["symbol"], f["date"]][0 if session == "open" else 1]))
                fees += fee
                if f["side"] == "buy":
                    cash -= amount + fee
                    shares[f["symbol"]], entry[f["symbol"]] = f["qty"], F(f["price"])
                else:
                    cash += amount - fee
                    made = f["qty"] * (F(f["price"]) - entry[f["symbol"]])
                    gross += made
                    case.assertEqual(F(f["gross"]), made)
                    case.assertEqual(F(f["net"]), made - 2 * fee)
                    case.assertEqual(F(f["entry_price"]), entry[f["symbol"]])
                    shares[f["symbol"]] = 0
                case.assertEqual(F(f["cash_after"]), cash, (name, f["date"], f["side"]))
            if session == "open":                    # marked at the close, before any final sale
                value = sum(n * F(prices[s, day["date"]][1]) for s, n in shares.items())
                case.assertEqual(F(day["cash"]), cash)
                case.assertEqual(F(day["position_value"]), value)
                case.assertEqual(F(day["marked_equity"]), cash + value)
        case.assertEqual(F(day["closing_equity"]), cash + sum(n * F(prices[s, day["date"]][1]) for s, n in shares.items()))
        case.assertEqual(F(day["net_so_far"]), F(day["closing_equity"]) - start)
    case.assertIsNone(pending)
    row = book["summary"]
    case.assertEqual(F(row["ending_cash"]), cash)
    case.assertEqual(F(row["net"]), cash - start)
    case.assertEqual(F(row["fees"]), fees)
    case.assertEqual(F(row["gross_price_pnl"]), gross)
    case.assertEqual(gross - fees, cash - start)
    return cash - start


def prices_of(quotes, symbol):
    return {(symbol, "2001-01-%02d" % day): pair for day, pair in enumerate(quotes, 1)}


class Allocation(unittest.TestCase):
    def test_the_fee_boundary_is_decided_on_every_digit(self):
        self.assertEqual(sp.allocate(10000, [("CAP", Decimal("9999"))]), ({"CAP": 1}, Decimal("0"), 2))
        shares, cash, _ = sp.allocate(10000, [("CAP", Decimal(JUST_ABOVE))])          # price + $1 fee is over the balance
        self.assertEqual((shares, cash), ({"CAP": 0}, Decimal("10000")))
        shares, cash, _ = sp.allocate(10000, [("CAP", Decimal(JUST_BELOW))])
        self.assertEqual(shares, {"CAP": 1})
        self.assertEqual(format(cash, "f"), "0." + "0" * 34 + "1")
        self.assertEqual(Fraction(cash), 10000 - 1 - F(JUST_BELOW))

    def test_second_share_and_many_stocks(self):
        price = Decimal("3333.33333333333333333333333333333333333")            # three of these and the fee: just under 10,001
        shares, cash, _ = sp.allocate(Decimal("10001"), [("A", price)], cap=5)
        self.assertEqual(shares, {"A": 3})
        self.assertEqual(Fraction(cash), 10001 - 1 - 3 * Fraction(price))
        shares, cash, _ = sp.allocate(Decimal("10000.99999999999999999999999999999999998"), [("A", price)], cap=5)
        self.assertEqual(shares, {"A": 2})                                         # one digit short of the third share

    def test_the_callers_context_is_left_alone_and_old_answers_stand(self):
        before = decimal.getcontext().copy()
        self.assertEqual(sp.allocate("10000", [("A", "101.25"), ("B", "55.5")]),
                         sp.allocate(Decimal("10000"), [("B", Decimal("55.5")), ("A", Decimal("101.25"))]))
        after = decimal.getcontext()
        self.assertEqual((before.prec, before.rounding, before.traps[decimal.Inexact]), (after.prec, after.rounding, after.traps[decimal.Inexact]))
        self.assertEqual(after.prec, 28)

    def test_an_amount_that_cannot_be_kept_is_refused_not_rounded(self):
        with self.assertRaises(sp.PortfolioProblem):
            sp.allocate(10000, [("A", Decimal("1E-%d" % (sp.EXACT_DIGITS + 5)))])


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def doc(self, name, quotes, symbol="Q"):
        return sp.run_panel(panel(self.tmp, name, symbol, quotes))

    def test_one_scored_day_reported_net_keeps_the_last_digit(self):
        quotes = WARM + [("6000.125", LONG)]
        doc = self.doc("one", quotes)
        hold = doc["strategies"]["buy_and_hold"]
        self.assertEqual([(f["side"], f["qty"], f["price"]) for f in hold["fills"]], [("buy", 1, "6000.125"), ("sell", 1, LONG)])
        self.assertEqual(hold["summary"]["net"], "-0.99499999999999999999999999999999999")
        self.assertEqual(hold["summary"]["ending_cash"], "9999.00500000000000000000000000000000001")
        self.assertEqual(hold["fills"][1]["cash_after"], "9999.00500000000000000000000000000000001")
        self.assertEqual(hold["fills"][1]["net"], "-0.99499999999999999999999999999999999")
        self.assertEqual(F(doc["strategies"]["momentum1"]["summary"]["net_minus_benchmark"]), -F("-0.99499999999999999999999999999999999"))
        self.assertEqual(replay(doc, "buy_and_hold", prices_of(quotes, "Q")), F(LONG) - F("6000.125") - 2)

    def test_entry_a_held_day_and_the_final_exit(self):
        quotes = WARM + [("6000.00000000000000000000000000000000007", "6003.00000000000000000000000000000000011"),
                         ("6004.5", "6002.99999999999999999999999999999999999"),
                         ("6001.00000000000000000000000000000000003", "6010.12345678901234567890123456789012345")]
        doc = self.doc("three", quotes)
        prices = prices_of(quotes, "Q")
        hold = doc["strategies"]["buy_and_hold"]
        self.assertEqual([(f["date"], f["session"], f["side"]) for f in hold["fills"]],
                         [("2001-01-12", "open", "buy"), ("2001-01-14", "close", "sell")])
        buy, sell = F(quotes[11][0]), F(quotes[13][1])
        days = hold["days"]
        self.assertEqual(F(days[0]["closing_equity"]), 10000 - buy - 1 + F(quotes[11][1]))       # entry day
        self.assertEqual(F(days[1]["closing_equity"]), 10000 - buy - 1 + F(quotes[12][1]))       # held, no order
        self.assertEqual((days[1]["orders"], days[1]["fees"]), (0, "0"))
        self.assertEqual(F(days[2]["marked_equity"]), 10000 - buy - 1 + sell)                    # last close, before the sale
        self.assertEqual(F(days[2]["closing_equity"]), 10000 - buy + sell - 2)                   # after the sale and its fee
        nets = {name: replay(doc, name, prices) for name in arena.ORDER}
        self.assertEqual(nets["buy_and_hold"], sell - buy - 2)
        self.assertTrue(any(doc["strategies"][n]["fills"] for n in arena.ORDER if n != "buy_and_hold"))
        for name in arena.ORDER:
            row = doc["strategies"][name]["summary"]
            self.assertEqual(F(row["net_minus_benchmark"]), nets[name] - nets["buy_and_hold"])
            for i, day in enumerate(doc["strategies"][name]["days"]):
                self.assertEqual(F(day["closing_equity_minus_benchmark"]), F(day["closing_equity"]) - F(days[i]["closing_equity"]))
            dd = doc["strategies"][name]["drawdown"]["largest_dollar_fall"]
            self.assertEqual(F(dd["amount"]), F(dd["peak"]) - F(dd["trough"]))
        # the written files say the same, digit for digit
        files = sp.outputs(doc)
        for r in csv.DictReader(io.StringIO(files["summary.csv"])):
            self.assertEqual(F(r["net"]), nets[r["strategy"]])
        for r in csv.DictReader(io.StringIO(files["fills.csv"])):
            if r["strategy"] == "buy_and_hold" and r["side"] == "sell":
                self.assertEqual(F(r["cash_after"]), 10000 - buy + sell - 2)
        self.assertEqual(json.loads(files["shared-portfolio.json"])["summary"], doc["summary"])

    def test_integrated_fee_boundary(self):
        for n, (price, filled, left) in enumerate((("9999", 1, Fraction(0)), (JUST_ABOVE, 0, Fraction(10000)),
                                                   (JUST_BELOW, 1, 10000 - 1 - F(JUST_BELOW)))):
            quotes = [(price, price)] * 12
            doc = self.doc("cap %d" % n, quotes, "CAP")
            hold = doc["strategies"]["buy_and_hold"]
            request = hold["requests"][0]
            self.assertEqual((request["granted"], request["outcome"]), (filled, "partial" if filled else "none"))
            self.assertEqual(len(hold["fills"]), 2 * filled)
            self.assertEqual(F(hold["days"][0]["cash"]), left)
            self.assertEqual(replay(doc, "buy_and_hold", prices_of(quotes, "CAP")), -2 * filled)
            self.assertEqual(hold["summary"]["net"].rstrip("0").rstrip("."), "-2" if filled else "")

    def test_five_close_target_uses_every_quoted_digit(self):
        for name, fourth, target in (("below", "99." + "9" * 35, "long"), ("equal", "100", "flat"),
                                     ("above", "100." + "0" * 34 + "1", "flat")):
            quotes = [("100", "100")] * 9 + [("100", fourth), ("100", "100"), ("100", "101")]
            day = sp.run_panel(panel(self.tmp, name, "Q", quotes))["strategies"]["sma5"]["days"][0]
            self.assertEqual(day["targets"]["Q"], target)
            self.assertEqual(len(day["entries"]), int(target == "long"))

    def test_custom_rules_decide_in_the_callers_context(self):
        seen = []

        def rule(closes, held):
            seen.append((decimal.getcontext().prec, decimal.getcontext().traps[decimal.Inexact]))
            return True, "always long"
        tapes = {"Q": [("2001-01-%02d" % d, "6000", "6000") for d in range(1, 12)] + [("2001-01-12", "6000.125", LONG)]}
        run = sp.run_portfolio(tapes, "2001-01-12", strategies=[{"id": "x", "role": "candidate", "rule": rule}])
        self.assertEqual(set(seen), {(28, False)})
        self.assertEqual(format(run["books"][0].cash, "f"), "9999.00500000000000000000000000000000001")
        self.assertEqual(decimal.getcontext().prec, 28)

    def test_same_answer_from_another_thread(self):
        path = panel(self.tmp, "thread", "Q", WARM + [("6000.125", LONG)])
        got = []
        worker = threading.Thread(target=lambda: got.append(sp.to_json(sp.run_panel(path))))
        worker.start()
        worker.join()
        self.assertEqual(got, [sp.to_json(sp.run_panel(path))])

    def test_saved_run_dashboard_listing_and_comparison_agree(self):
        out = os.path.join(self.tmp, "runs")
        os.mkdir(out)
        quotes = WARM + [("6000.125", LONG)]
        one = pr.run(panel(self.tmp, "one", "Q", quotes), out, name="one")          # the page builder refuses any mismatch
        other = pr.run(panel(self.tmp, "other", "Q", WARM + [("6000.125", "6001.13")]), out, name="other")
        run = sr.describe(one)
        self.assertEqual(run["holding_net"], Decimal("-0.99499999999999999999999999999999999"))
        self.assertEqual(Fraction(run["difference"]), 2 - (F(LONG) - F("6000.125")))
        self.assertEqual(sr.cells(run)[4:], ("$0.00 (break-even)", "+$0.99499999999999999999999999999999999 (ahead of holding)"))
        self.assertIn("That is $0.99499999999999999999999999999999999 more than holding", sr.verdict(run))
        self.assertEqual(sr.money(Decimal("-0.99499999999999999999999999999999999")), "-$0.99499999999999999999999999999999999")
        result = sc.compare(one, other)
        self.assertEqual(sc.cells(result, "buy_and_hold")[1:], ("-$0.99499999999999999999999999999999999 (loss)", "$2.00", "the benchmark",
                                                                "-$0.995 (loss)", "$2.00", "the benchmark"))
        self.assertEqual(sc.cells(result, "sma5")[3], "+$0.99499999999999999999999999999999999 (ahead)")
        self.assertEqual(result["history"], sc.DIFFERENT)                          # one digit in the 35th place
        with open(os.path.join(one, "dashboard.html"), encoding="utf-8") as f:
            self.assertIn("999900500000000000000000000000000000001", f.read())    # closing equity, exact, in the page data


if __name__ == "__main__":
    unittest.main()

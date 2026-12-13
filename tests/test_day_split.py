"""The day split on local pages: overnight move, open-to-close move, fees and net, from exact prices and holdings."""
import os
import shutil
import tempfile
import unittest
from decimal import Decimal

from paperarena import portfolio_run as pr
from paperarena import shared_portfolio as sp

from tests.portfolio_fixtures import half_cent_tapes, page_data, write_panel


def split(account, index):
    """What the page computes for one day, here in Python integers from the page's own data."""
    today = account["days"][index]
    before = {p["symbol"]: p for p in account["days"][index - 1]["stocks"]} if index else {}
    opening = {}
    for fill in today["fills"]:
        if fill["session"] == "open":
            opening[fill["symbol"]] = opening.get(fill["symbol"], 0) + fill["shares"]
    overnight = session = 0
    for p in today["stocks"]:
        carried = before[p["symbol"]]["shares"] if before else 0
        if carried:
            overnight += carried * (int(p["open"]) - int(before[p["symbol"]]["close"]))
        session += (carried + opening.get(p["symbol"], 0)) * (int(p["close"]) - int(p["open"]))
    fees = sum(int(f["fee"]) for f in today["fills"])
    return overnight, session, fees, overnight + session - fees


def marked(tapes, start, book):
    """The same split from the tapes and the engine's own fills by marking cash and positions, in Decimal."""
    opens = {(d, s): o for s, rows in tapes.items() for d, o, _ in rows}
    closes = {(d, s): c for s, rows in tapes.items() for d, _, c in rows}
    cash, shares, equity, out = Decimal(10000), {s: 0 for s in tapes}, Decimal(10000), []
    for day in book["days"]:
        date = day["date"]
        before = cash + sum(n * Decimal(opens[date, s]) for s, n in shares.items())
        fees = Decimal(0)
        todays = [f for f in book["fills"] if f["date"] == date]
        for f in todays:
            if f["session"] == "open":
                sign = 1 if f["side"] == "buy" else -1
                shares[f["symbol"]] += sign * f["qty"]
                cash -= sign * f["qty"] * Decimal(f["price"]) + Decimal(f["fee"])
                fees += Decimal(f["fee"])
        after = cash + sum(n * Decimal(opens[date, s]) for s, n in shares.items())
        at_close = cash + sum(n * Decimal(closes[date, s]) for s, n in shares.items())
        for f in todays:
            if f["session"] == "close":
                shares[f["symbol"]] -= f["qty"]
                cash += f["qty"] * Decimal(f["price"]) - Decimal(f["fee"])
                fees += Decimal(f["fee"])
        new = cash + sum(n * Decimal(closes[date, s]) for s, n in shares.items())
        out.append((before - equity, at_close - after, fees, new - equity))
        equity = new
    return out


class DaySplit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "runs")
        os.mkdir(self.out)

    def test_two_stock_hand_exercise(self):
        # A: closes 1150, then open 1200 close 1000, then open 900 close 950. B: 650, then 700/750, then 760/800.
        # Everyone buys 5 A and 5 B at the first open. Holding keeps both to the last close; the candidates
        # sell A at the second open and B at the last close.
        models = page_data(pr.run(pr.EXAMPLE_PANEL, self.out, name="example"))[1]["local-run"]["models"]
        self.assertEqual(models["buy_hold"]["days"][0]["stocks"][0]["open"], "120000")
        # day 1, all four: no overnight; 5*(1000-1200) + 5*(750-700) = -750; two $1 orders; net -752
        # day 2 holding: 5*(900-1000) + 5*(760-750) = -450 overnight; 5*(950-900) + 5*(800-760) = +450; two closing sales
        # day 2 candidates: the same -450 overnight (A was still held overnight); only B's 5*(800-760) = +200; two orders
        self.assertEqual([split(models["buy_hold"], i) for i in (0, 1)], [(0, -75000, 200, -75200), (-45000, 45000, 200, -200)])
        for name in ("momentum1", "sma5", "breakout10"):
            self.assertEqual([split(models[name], i) for i in (0, 1)], [(0, -75000, 200, -75200), (-45000, 20000, 200, -25200)])
        for account in models.values():
            for i, day in enumerate(account["days"]):
                self.assertEqual(split(account, i)[3], int(day["pnl"]))

    def test_fractional_prices_stay_exact_and_match_a_cash_marking_replay(self):
        tapes, start, end = half_cent_tapes()
        panel = write_panel(os.path.join(self.tmp, "half"), tapes, start, end)
        study = page_data(pr.run(panel, self.out, name="half"))[1]["local-run"]
        unit = int(study["unit"])
        self.assertGreater(unit, 100)                                    # half cents need a finer unit
        read, first, _, _ = sp.read_panel(panel)
        doc = sp.build(sp.run_portfolio(read, first), [], "", "")
        quiet = 0
        for name, book in doc["strategies"].items():
            account = study["models"][pr.PAGE_NAME.get(name, name)]
            want = marked(tapes, start, book)
            for i, day in enumerate(account["days"]):
                got = split(account, i)
                self.assertEqual(tuple(Decimal(v) / unit for v in got), want[i], (name, day["date"]))
                self.assertEqual(got[3], int(day["pnl"]))
                if not day["fills"] and i and any(p["shares"] for p in account["days"][i - 1]["stocks"]):
                    quiet += 1                                           # no orders, yet the day is not flat
                    self.assertEqual(got[2], 0)
                    self.assertNotEqual(got[3], 0)
        self.assertGreater(quiet, 0)

    def test_final_day_counts_its_session_before_the_closing_sale(self):
        models = page_data(pr.run(pr.EXAMPLE_PANEL, self.out, name="example"))[1]["local-run"]["models"]
        last = models["buy_hold"]["days"][-1]
        self.assertTrue(all(p["shares"] == 0 for p in last["stocks"]))   # sold by the end of the day
        self.assertEqual([f["session"] for f in last["fills"]], ["close", "close"])
        self.assertEqual(split(models["buy_hold"], 1)[1], 45000)         # yet the last session's move is counted

    def test_without_opens_the_page_data_has_none_and_wrong_opens_are_refused(self):
        tapes, start, _, _ = sp.read_panel(pr.EXAMPLE_PANEL)
        doc = sp.build(sp.run_portfolio(tapes, start), [], "", "")
        scored = {d["date"] for d in doc["strategies"]["buy_and_hold"]["days"]}
        closes = {(d, s): c for s, rows in tapes.items() for d, _, c in rows if d in scored}
        opens = {(d, s): o for s, rows in tapes.items() for d, o, _ in rows if d in scored}
        old = pr.page_study(doc, closes, "t", "l")
        self.assertFalse(any("open" in p for a in old["models"].values() for d in a["days"] for p in d["stocks"]))
        new = pr.page_study(doc, closes, "t", "l", opens)
        self.assertTrue(all("open" in p for a in new["models"].values() for d in a["days"] for p in d["stocks"]))
        for a_old, a_new in zip(old["models"].values(), new["models"].values()):      # nothing else changes
            for d_old, d_new in zip(a_old["days"], a_new["days"]):
                self.assertEqual(d_old["stocks"], [{k: v for k, v in p.items() if k != "open"} for p in d_new["stocks"]])
                self.assertEqual({k: v for k, v in d_old.items() if k != "stocks"}, {k: v for k, v in d_new.items() if k != "stocks"})
        wrong = dict(opens)
        key = sorted(wrong)[0]                       # first day, where shares are bought at this very print
        wrong[key] = wrong[key] + 1
        with self.assertRaises(pr.RunProblem) as caught:
            pr.page_study(doc, closes, "t", "l", wrong)
        self.assertIn("do not add up", str(caught.exception))

    def test_page_has_the_breakdown_and_the_old_data_label(self):
        html = page_data(pr.run(pr.EXAMPLE_PANEL, self.out, name="example"))[0]
        for part in ('id="daySplit"', 'id="daySplitOvernightOwn"', 'id="daySplitSessionHolding"', 'id="daySplitFeesGap"',
                     'id="daySplitNetOwn"', 'id="daySplitMissing"', "Opening prices were not saved",
                     "A closing price needed for this calculation was not saved",
                     "The recorded daily net result, fills and fees are available in the day ledger.",
                     'id="days"', 'id="ranks"', 'id="positions"'):
            self.assertIn(part, html)


if __name__ == "__main__":
    unittest.main()

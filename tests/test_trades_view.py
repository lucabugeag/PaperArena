"""The completed-trades view needs nothing new in the page data: every trade is a buy fill and the sale that closed it."""
import os
import shutil
import tempfile
import unittest

from paperarena import portfolio_run as pr

from tests.portfolio_fixtures import half_cent_tapes, page_data, write_panel


def pair(account):
    """Buy fills paired with their sales in execution order, as the page does it; amounts in the page's whole units."""
    waiting, trades = {}, []
    for day in account["days"]:
        for fill in day["fills"]:
            if fill["shares"] > 0:
                assert fill["symbol"] not in waiting
                waiting[fill["symbol"]] = (day["date"], fill)
            else:
                bought, buy = waiting.pop(fill["symbol"])
                assert buy["shares"] == -fill["shares"]
                gross = buy["shares"] * (int(fill["price"]) - int(buy["price"]))
                trades.append({"symbol": fill["symbol"], "bought": bought, "sold": day["date"], "session": fill["session"],
                               "gross": gross, "net": gross - int(buy["fee"]) - int(fill["fee"])})
    assert not waiting
    return trades


class TradesView(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "runs")
        os.mkdir(self.out)

    def test_two_stock_hand_exercise(self):
        html, data = page_data(pr.run(pr.EXAMPLE_PANEL, self.out, name="example"))
        models = data["local-run"]["models"]
        # holding: A 5 x (950 - 1200) - 2 = -1252, B 5 x (800 - 700) - 2 = +498, both at the final close
        self.assertEqual([(t["symbol"], t["net"], t["session"]) for t in pair(models["buy_hold"])],
                         [("A", -125200, "close"), ("B", 49800, "close")])
        # candidates: A sold at the second open, 5 x (900 - 1200) - 2 = -1502; B as holding
        self.assertEqual([(t["symbol"], t["bought"], t["sold"], t["net"], t["session"]) for t in pair(models["momentum1"])],
                         [("A", "2001-01-17", "2001-01-18", -150200, "open"), ("B", "2001-01-17", "2001-01-18", 49800, "close")])
        for part in ('id="trades"', 'id="tradesWins"', 'id="tradesMeanLoss"', 'id="tradesMedian"', 'id="tradeDetail"', 'id="tradeExitFee"',
                     'id="tradeRows"', 'id="tradesMonth"', "An average describes these recorded trades only"):
            self.assertIn(part, html)

    def test_trades_add_up_to_each_account_with_fractional_prices(self):
        tapes, start, end = half_cent_tapes()
        panel = write_panel(os.path.join(self.tmp, "half"), tapes, start, end)
        models = page_data(pr.run(panel, self.out, name="half"))[1]["local-run"]["models"]
        for name, account in models.items():
            trades = pair(account)
            self.assertEqual(sum(t["net"] for t in trades), int(account["net"]), name)
            self.assertEqual(2 * len(trades), sum(len(d["fills"]) for d in account["days"]), name)


if __name__ == "__main__":
    unittest.main()

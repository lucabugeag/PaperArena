"""The page data behind "why this strategy bought, sold, held or stayed in cash": warm-up closes, cap and fee."""
import json
import re
import shutil
import tempfile
import unittest

from paperarena import portfolio_run as pr
from paperarena import shared_portfolio as sp

from tests.portfolio_fixtures import panel


def study_of(page):
    data = re.search(r'<script id="portfolioData" type="application/json">(.*?)</script>', page, re.S).group(1)
    return next(iter(json.loads(data).values()))


class WhyData(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_example_carries_the_eleven_warm_up_closes_cap_and_fee(self):
        files = pr.prepare(pr.EXAMPLE_PANEL)
        study = study_of(files["dashboard.html"])
        doc = json.loads(files["shared-portfolio.json"])
        self.assertEqual(len(study["warm"]["dates"]), 11)
        self.assertEqual((study["warm"]["dates"][0], study["warm"]["dates"][-1]),
                         (doc["sessions"]["warmup_first"], doc["sessions"]["warmup_last"]))
        self.assertEqual(sorted(study["warm"]["closes"]), ["A", "B"])
        # the engine's first dated decision used exactly the last warm-up close the page was given
        for d in doc["strategies"]["momentum1"]["decisions"]:
            if d["date"] == doc["sessions"]["warmup_last"]:
                self.assertEqual(int(study["warm"]["closes"][d["symbol"]][-1]), int(float(d["close"]) * int(study["unit"])))
        self.assertEqual((study["cap"], study["fee"], study["unit"]), (10, "100", "100"))
        for part in ('id="whyStock"', 'id="whyBox"', 'id="whyInputs"', "strictly above the close before it"):
            self.assertIn(part, files["dashboard.html"])

    def test_finer_warm_up_prices_set_the_unit_and_change_no_result(self):
        quotes = [("6000", "6000.0005")] + [("6000", "6000")] * 10 + [("6000.125", "6001.13")]
        coarse = [("6000", "6000")] * 11 + [("6000.125", "6001.13")]
        fine = pr.prepare(panel(self.tmp, "fine", "Q", quotes))
        plain = pr.prepare(panel(self.tmp, "plain", "Q", coarse))
        a, b = study_of(fine["dashboard.html"]), study_of(plain["dashboard.html"])
        self.assertEqual((a["unit"], b["unit"]), ("10000", "1000"))
        self.assertEqual(a["warm"]["closes"]["Q"][0], "60000005")
        self.assertEqual(int(a["models"]["buy_hold"]["net"]) * 1000, int(b["models"]["buy_hold"]["net"]) * 10000)
        self.assertEqual(fine["summary.csv"], plain["summary.csv"])

    def test_each_stock_keeps_its_own_history_and_a_missing_close_stays_missing(self):
        tapes, start, inputs, description = sp.read_panel(pr.EXAMPLE_PANEL)
        doc = sp.build(sp.run_portfolio(tapes, start), inputs, description, "")
        scored = {d["date"] for d in doc["strategies"]["buy_and_hold"]["days"]}
        closes = {(d, s): c for s, rows in tapes.items() for d, _, c in rows if d in scored}
        before = {s: [(d, c) for d, _, c in rows if d < start][-11:] for s, rows in tapes.items()}
        del before["B"][-3]                                    # B has no close for one session A has
        before["B"] = before["B"][4:]
        study = pr.page_study(doc, closes, "t", "l", None, before)
        self.assertEqual(study["warm"]["dates"], [d for d, _ in before["A"]])
        self.assertNotIn(None, study["warm"]["closes"]["A"])
        b = study["warm"]["closes"]["B"]
        self.assertEqual([i for i, value in enumerate(b) if value is None], [0, 1, 2, 3, 8])
        self.assertEqual(b[-2:], study_of(pr.prepare(pr.EXAMPLE_PANEL)["dashboard.html"])["warm"]["closes"]["B"][-2:])
        json.dumps(study)                                      # nulls survive into the page data as they are

    def test_a_study_built_without_warm_up_closes_says_nothing_about_them(self):
        tapes, start, inputs, description = sp.read_panel(pr.EXAMPLE_PANEL)
        doc = sp.build(sp.run_portfolio(tapes, start), inputs, description, "")
        scored = {d["date"] for d in doc["strategies"]["buy_and_hold"]["days"]}
        closes = {(d, s): c for s, rows in tapes.items() for d, _, c in rows if d in scored}
        study = pr.page_study(doc, closes, "t", "l")
        self.assertNotIn("warm", study)
        self.assertNotIn("cap", study)


if __name__ == "__main__":
    unittest.main()

"""Local shared runs: the per-run folder, the offline page data, refusals and repeated clicks."""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from decimal import Decimal

from paperarena import portfolio_run as pr
from paperarena import shared_portfolio as sp

from tests.portfolio_fixtures import (
    EXAMPLE, SESSIONS, half_cent_tapes, page_data, price_folder, tree, write_panel,
)


class FolderRun(unittest.TestCase):
    """A run straight from a folder of daily CSVs: prepared by the normal preparer, kept, replayable."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "runs")
        os.mkdir(self.out)
        self.prices = price_folder(os.path.join(self.tmp, "prices"))
        self.calendar = os.path.join(self.tmp, "sessions.csv")
        with open(self.calendar, "w", encoding="utf-8", newline="") as f:
            f.write("Date\n" + "".join(d + "\n" for d in SESSIONS))

    def go(self, **more):
        return pr.run_folder(self.prices, "2001-01-17", "2001-01-18", self.out, **more)

    def test_hand_exercise_from_csv_folder_keeps_its_prepared_inputs(self):
        before = tree(self.prices)
        folder = self.go(name="mine")
        self.assertEqual(before, tree(self.prices))                      # the price files were only read
        self.assertEqual(os.listdir(self.out), ["mine"])                 # no working folder is left
        self.assertEqual(sorted(os.listdir(folder)), sorted(pr.ENGINE_FILES + (pr.DASHBOARD, pr.KEPT_PANEL)))
        self.assertEqual(sorted(os.listdir(os.path.join(folder, "panel"))), ["inputs.json", "prepare.json", "tapes"])
        with open(os.path.join(folder, "shared-portfolio.json"), encoding="utf-8") as f:
            doc = json.load(f)
        ending = {r["strategy"]: r["ending_cash"] for r in doc["summary"]}
        self.assertEqual(ending, {"buy_and_hold": "9246", "momentum1": "8996", "sma5": "8996", "breakout10": "8996"})
        # the kept tapes are the bundled example's tapes byte for byte: 11 warm-up sessions, then the scored days
        for symbol in ("A", "B"):
            with open(os.path.join(folder, "panel", "tapes", symbol + ".csv"), "rb") as f, \
                    open(os.path.join(EXAMPLE, "tapes", symbol + ".csv"), "rb") as g:
                self.assertEqual(f.read(), g.read())
        with open(os.path.join(folder, "panel", "prepare.json"), encoding="utf-8") as f:
            receipt = json.load(f)
        self.assertEqual(receipt["selection"]["warmup_sessions"], 11)
        self.assertEqual(receipt["selection"]["warmup_first_date"], "2001-01-02")
        self.assertFalse(receipt["declared_synthetic"])
        for stock in receipt["stocks"]:                                  # source hashes are of the user's own files
            with open(os.path.join(self.prices, stock["source"]["file_name"]), "rb") as f:
                self.assertEqual(stock["source"]["sha256"], hashlib.sha256(f.read()).hexdigest())
            self.assertEqual(stock["source"]["rows_before_warmup_not_copied"], 1)
            self.assertEqual(stock["source"]["rows_after_end_not_copied"], 2)
            self.assertEqual(stock["source"]["other_columns_not_copied"], ["High"])
        study = json.dumps(page_data(folder)[1]["local-run"])
        self.assertIn("the price folder prices, scored 2001-01-17 to 2001-01-18", study)
        self.assertIn("Local run mine", study)

    def test_kept_inputs_replay_to_the_same_engine_files(self):
        folder = self.go(name="first")
        again = pr.run(os.path.join(folder, "panel", "inputs.json"), self.out, name="again")
        example = pr.run(pr.EXAMPLE_PANEL, self.out, name="example")
        for name in pr.ENGINE_FILES:
            with open(os.path.join(folder, name), "rb") as f, open(os.path.join(again, name), "rb") as g:
                self.assertEqual(f.read(), g.read(), name)
        for name in ("summary.csv", "days.csv", "positions.csv", "requests.csv", "fills.csv"):
            with open(os.path.join(folder, name), "rb") as f, open(os.path.join(example, name), "rb") as g:
                self.assertEqual(f.read(), g.read(), name)
        self.assertEqual(sorted(os.listdir(os.path.join(folder, "panel"))), ["inputs.json", "prepare.json", "tapes"])

    def test_invented_flag_and_calendar_are_recorded(self):
        folder = self.go(name="cal", synthetic=True, calendar=self.calendar)
        with open(os.path.join(folder, "panel", "inputs.json"), encoding="utf-8") as f:
            self.assertIs(json.load(f)["synthetic"], True)
        with open(os.path.join(folder, "panel", "prepare.json"), encoding="utf-8") as f:
            receipt = json.load(f)
        self.assertTrue(receipt["declared_synthetic"])
        with open(self.calendar, "rb") as f:
            self.assertEqual(receipt["calendar"]["sha256"], hashlib.sha256(f.read()).hexdigest())
        self.assertEqual(receipt["calendar"]["checked_sessions"], 13)
        self.assertIn(pr.INVENTED, page_data(folder)[1]["local-run"]["local"])
        self.assertNotIn("supplied by the user", page_data(folder)[0])
        lines = "\n".join(pr.prepared_lines(folder))
        self.assertIn("prepared 2 stocks (A, B), scored 2001-01-17 to 2001-01-18 (2 sessions) after 11 warm-up", lines)
        self.assertIn("marked as invented", lines)
        self.assertIn("exactly the sessions of calendar sessions.csv", lines)
        plain = "\n".join(pr.prepared_lines(self.go(name="plain")))
        self.assertIn("a day missing from all of them would not be noticed", plain)
        self.assertNotIn("invented", plain)

    def test_page_says_invented_or_user_supplied_and_engine_files_do_not_change(self):
        marked = self.go(name="marked", synthetic=True)
        unmarked = self.go(name="unmarked")
        replay = pr.run(os.path.join(marked, "panel", "inputs.json"), self.out, name="replay")   # prepared-panel mode
        with open(os.path.join(marked, "panel", "inputs.json"), encoding="utf-8") as f:
            listed = json.load(f)
        self.assertIs(listed["synthetic"], True)
        self.assertNotIn("description", listed)                          # the mark must not depend on a description
        for folder, invented in ((marked, True), (replay, True), (unmarked, False)):
            html, data = page_data(folder)
            note = data["local-run"]["local"]
            self.assertTrue(note.startswith(pr.INVENTED if invented else pr.SUPPLIED), note)
            self.assertEqual("declared invented" in note, invented)
            self.assertEqual("supplied by the user" in note, not invented)
            self.assertNotIn("verified", html)
            for name in pr.ENGINE_FILES:                                 # the numbers are an ordinary replay's
                if name in ("shared-portfolio.json", "report.md") and folder is unmarked:
                    continue                                             # these two name the inputs.json digest-free list only
                with open(os.path.join(folder, name), "rb") as f, open(os.path.join(replay, name), "rb") as g:
                    self.assertEqual(f.read(), g.read(), (os.path.basename(folder), name))
        # a hand-made prepared panel: marked without any description, then with the mark removed
        for flag, words in ((True, pr.INVENTED), (False, pr.SUPPLIED), (None, pr.SUPPLIED), ("yes", pr.SUPPLIED)):
            panel = os.path.join(self.tmp, "hand-%s" % flag)
            shutil.copytree(os.path.join(marked, "panel"), panel)
            doc = {"matches": listed["matches"]}
            if flag is not None:
                doc["synthetic"] = flag
            with open(os.path.join(panel, "inputs.json"), "w", encoding="utf-8") as f:
                json.dump(doc, f)
            folder = pr.run(os.path.join(panel, "inputs.json"), self.out, name="hand-%s" % flag)
            self.assertTrue(page_data(folder)[1]["local-run"]["local"].startswith(words))
            for name in ("summary.csv", "days.csv", "positions.csv", "requests.csv", "fills.csv"):
                with open(os.path.join(folder, name), "rb") as f, open(os.path.join(replay, name), "rb") as g:
                    self.assertEqual(f.read(), g.read(), name)
        self.assertTrue(page_data(pr.run(pr.EXAMPLE_PANEL, self.out, name="example"))[1]["local-run"]["local"].startswith(pr.INVENTED))

    def test_a_day_missing_from_every_file_needs_the_calendar(self):
        shutil.rmtree(self.prices)
        price_folder(self.prices, drop={("A", "2001-01-10"), ("B", "2001-01-10")})
        folder = self.go(name="unnoticed")                               # the files agree, so nothing can be noticed
        self.assertIn("a day missing from all of them would not be noticed", "\n".join(pr.prepared_lines(folder)))
        with open(os.path.join(folder, "panel", "prepare.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["selection"]["warmup_first_date"], "2000-12-29")   # an earlier row was pulled in
        self.refused("2001-01-10 (warm-up): declared session missing from A, B (every price file)", calendar=self.calendar)
        self.assertEqual(pr.prepared_lines(pr.run(pr.EXAMPLE_PANEL, self.out, name="panel-run")), [])

    def refused(self, *texts, **more):
        before = (tree(self.prices), sorted(os.listdir(self.out)), sorted(os.listdir(self.tmp)))
        with self.assertRaises(pr.RunProblem) as caught:
            self.go(**more)
        self.assertEqual(before, (tree(self.prices), sorted(os.listdir(self.out)), sorted(os.listdir(self.tmp))))
        for text in texts:
            self.assertIn(text, str(caught.exception))
        return str(caught.exception)

    def test_missing_day_against_a_calendar_is_named_and_nothing_is_saved(self):
        shutil.rmtree(self.prices)
        price_folder(self.prices, drop={("B", "2001-01-10"), ("A", "2001-01-17"), ("B", "2001-01-17")})
        text = self.refused("no run was made", "2001-01-10 (warm-up): declared session missing from B",
                            "2001-01-17 (scored): declared session missing from A, B (every price file)",
                            "No date is moved or filled in", calendar=self.calendar)
        self.assertNotIn("--", text)                                     # no command-line option names in the window

    def test_missing_day_in_one_file_without_a_calendar_is_named(self):
        shutil.rmtree(self.prices)
        price_folder(self.prices, drop={("B", "2001-01-10")})
        self.refused("do not share one set of dates", "2001-01-10: used by A; not among the selected rows of B")

    def test_other_refusals_leave_nothing_behind(self):
        for kwargs, text in (({"calendar": os.path.join(self.tmp, "absent.csv")}, "is not a file"),
                             ({"name": "bad/name"}, "run name"),
                             ({"sources": os.path.join(self.tmp, "nowhere")}, "")):
            self.refused(text, **kwargs)
        for start, end, text in (("2001-01-17", "2001-02-30", "the last scored date '2001-02-30' is not a real"),
                                 ("17/01/2001", "2001-01-18", "the first scored date '17/01/2001' is not a real"),
                                 ("2001-01-18", "2001-01-17", "the first scored date 2001-01-18 is after the last scored date"),
                                 ("", "2001-01-18", "first and the last scored date"),
                                 ("2001-01-03", "2001-01-18", "")):          # too few rows before the start
            with self.assertRaises(pr.RunProblem) as caught:
                pr.run_folder(self.prices, start, end, self.out)
            self.assertIn(text, str(caught.exception))
            self.assertEqual(os.listdir(self.out), [])
        for prices, destination, text in ((os.path.join(self.tmp, "absent"), self.out, "is not a folder"),
                                          (self.prices, os.path.join(self.tmp, "absent"), "existing destination"),
                                          (self.prices, self.prices, "price files stay untouched")):
            before = tree(self.prices)
            with self.assertRaises(pr.RunProblem) as caught:
                pr.run_folder(prices, "2001-01-17", "2001-01-18", destination)
            self.assertIn(text, str(caught.exception))
            self.assertEqual(before, tree(self.prices))
        with open(os.path.join(self.prices, "B.csv"), "a", encoding="utf-8") as f:
            f.write("not a row\n")
        self.refused("B.csv")

    def test_runs_are_never_overwritten(self):
        shutil.rmtree(self.prices)
        price_folder(self.prices)
        now = __import__("datetime").datetime(2026, 1, 2, 3, 4, 5)
        first = pr.run_folder(self.prices, "2001-01-17", "2001-01-18", self.out, now=now)
        second = pr.run_folder(self.prices, "2001-01-17", "2001-01-18", self.out, now=now)
        self.assertEqual([os.path.basename(first), os.path.basename(second)], ["shared-run-20260102-030405", "shared-run-20260102-030405-2"])
        self.assertIn("Local run shared-run-20260102-030405-2 ", json.dumps(page_data(second)[1]))
        kept = tree(first)
        self.go(name="named")
        self.refused("never overwritten", name="named")
        self.assertEqual(kept, tree(first))

    def test_failure_while_saving_leaves_no_partial_run(self):
        real = pr.prepare

        def partial(panel, sources=None, label="", origin=None):
            files = real(panel, sources, label, origin)
            del files["report.md"]
            return files

        def killed(*a, **k):
            raise KeyboardInterrupt()                                    # as if the program were stopped mid-save

        for stand_in, error in ((partial, KeyError), (killed, KeyboardInterrupt)):
            pr.prepare = stand_in
            try:
                with self.assertRaises(error):
                    self.go()
            finally:
                pr.prepare = real
            self.assertEqual(os.listdir(self.out), [])

    def test_window_runner_runs_one_folder_job_at_a_time(self):
        gate, got = threading.Event(), []

        def slow(*a, **k):
            gate.wait(5)
            return pr.run_folder(*a, **k)

        runner = pr.Runner(folder_work=slow)
        done = threading.Event()

        def finished(folder, error):
            got.append((folder, error))
            done.set()

        self.assertTrue(runner.start_folder(self.prices, "2001-01-17", "2001-01-18", self.out, finished, synthetic=True,
                                            calendar=self.calendar))
        self.assertFalse(runner.start_folder(self.prices, "2001-01-17", "2001-01-18", self.out, finished))
        self.assertFalse(runner.start(pr.EXAMPLE_PANEL, self.out, finished))
        gate.set()
        self.assertTrue(done.wait(10))
        self.assertEqual(len(os.listdir(self.out)), 1)
        self.assertIsNone(got[0][1])
        self.assertTrue(os.path.isfile(os.path.join(got[0][0], "panel", "prepare.json")))
        done.clear()
        shutil.rmtree(self.prices)
        price_folder(self.prices, drop={("A", "2001-01-12")})
        self.assertTrue(runner.start_folder(self.prices, "2001-01-17", "2001-01-18", self.out, finished, calendar=self.calendar))
        self.assertTrue(done.wait(10))
        self.assertIsNone(got[1][0])
        self.assertIn("2001-01-12 (warm-up): declared session missing from A", got[1][1])
        self.assertEqual(len(os.listdir(self.out)), 1)

    def test_command(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pr.main(["--prices", self.prices, "--start", "2001-01-17", "--end", "2001-01-18", "--synthetic",
                            "--calendar", self.calendar, "--out", self.out, "--name", "cli"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("prepared 2 stocks (A, B)", out.getvalue())
        self.assertIn("momentum1     ending balance $8996", out.getvalue())
        self.assertIn("buy_and_hold  ending balance $9246", out.getvalue())
        for args, text in ((["--prices", self.prices, "--out", self.out], "first and the last scored date"),
                           (["--prices", self.prices, "--example", "--out", self.out], "exactly one of"),
                           (["--prices", self.prices, "--start", "2001-01-17", "--end", "2001-01-19", "--calendar",
                             self.calendar, "--out", self.out, "--name", "cli"], "already exists")):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(pr.main(args), 2)
            self.assertIn("STOPPED: ", err.getvalue())
            self.assertIn(text, err.getvalue())
        self.assertEqual(os.listdir(self.out), ["cli"])


class LocalRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "runs")
        os.mkdir(self.out)
        self.loose = os.path.join(self.tmp, "loose")
        os.mkdir(self.loose)

    def test_sale_proceeds_too_small_to_pay_fee(self):
        # A momentum entry uses every dollar. Ten shares sell the next morning for ten cents.
        warm = [(d, "10", str(i + 10)) for i, d in enumerate(SESSIONS[:11])]
        days = SESSIONS[11:13]
        tapes = {"A": warm + [(days[0], "999.90", "0.01"), (days[1], "0.01", "1")]}
        panel = write_panel(os.path.join(self.tmp, "cheap-exit"), tapes, *days)
        with self.assertRaisesRegex(pr.RunProblem, "could not cover the .* order fees"):
            pr.run(panel, self.out, name="stopped")
        self.assertEqual(os.listdir(self.out), [])
        with self.assertRaisesRegex(AssertionError, "different failure"):
            pr.explain_cash_deficit(AssertionError("different failure"))

    def test_two_stock_hand_exercise(self):
        before = tree(EXAMPLE)
        folder = pr.run(pr.EXAMPLE_PANEL, self.out, name="hand")
        self.assertEqual(tree(EXAMPLE), before, "the example inputs changed")
        self.assertEqual(sorted(os.listdir(folder)), sorted(pr.ENGINE_FILES + (pr.DASHBOARD,)))
        self.assertEqual(len(pr.ENGINE_FILES), 7)
        with open(os.path.join(folder, "shared-portfolio.json"), encoding="utf-8") as f:
            doc = json.load(f)
        ending = {r["strategy"]: r["ending_cash"] for r in doc["summary"]}
        self.assertEqual(ending, {"buy_and_hold": "9246", "momentum1": "8996", "sma5": "8996", "breakout10": "8996"})
        self.assertEqual((doc["parameters"]["starting_cash_per_strategy"], doc["parameters"]["fee_per_filled_order"],
                          doc["parameters"]["share_cap_per_stock"], doc["rules"]["version"]), ("10000", "1", 10, "shared-cash-1"))
        self.assertEqual([r["strategy"] for r in doc["summary"]], ["buy_and_hold", "momentum1", "sma5", "breakout10"])
        # the seven files are exactly what the normal simulator saves
        normal = sp.outputs(sp.run_panel(pr.EXAMPLE_PANEL))
        for name in pr.ENGINE_FILES:
            with open(os.path.join(folder, name), encoding="utf-8", newline="") as f:
                self.assertEqual(f.read(), normal[name], name)
        html, data = page_data(folder)
        self.assertEqual(list(data), ["local-run"])
        study = data["local-run"]
        self.assertEqual((study["unit"], study["exact"]), ("100", True))        # amounts travel as whole-number text
        self.assertEqual(study["models"]["momentum1"]["days"][-1]["equity"], "899600")
        self.assertEqual(study["models"]["buy_hold"]["days"][-1]["equity"], "924600")
        self.assertEqual([d["equity"] for d in study["models"]["momentum1"]["days"]], ["924800", "899600"])
        self.assertEqual(study["models"]["momentum1"]["days"][1]["cash"], "899600")
        self.assertEqual((study["models"]["momentum1"]["gross"], study["models"]["momentum1"]["fees"], study["models"]["momentum1"]["net"]),
                         ("-100000", "400", "-100400"))
        self.assertEqual(study["models"]["momentum1"]["attribution"], {"A": "-150200", "B": "49800"})
        self.assertEqual(study["models"]["momentum1"]["days"][0]["stocks"][0]["shares"], 5)      # share counts stay numbers
        self.assertIn("hand", study["local"])
        self.assertIn("$1 per filled order", study["local"])

    def test_page_is_self_contained_and_has_only_local_data(self):
        folder = pr.run(pr.EXAMPLE_PANEL, self.out, name="portable")
        html, data = page_data(folder)
        self.assertEqual(re.findall(r"<!--[A-Z]+-->", html), [])
        self.assertEqual(re.findall(r'\b(?:src|action)\s*=', html), [])
        for link in re.findall(r'href="([^"]*)"', html):
            self.assertTrue(link.startswith(("#", "?", "data:")), link)
        for word in ("https://", "http://", "//cdn", "@import", "url(", "fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "localStorage"):
            self.assertEqual(html.replace("http://www.w3.org/2000/svg", "").count(word), 0, word)
        self.assertNotIn('href="PaperArena.html"', html)
        self.assertIn('<script id="feeData" type="application/json">{}</script>', html)
        self.assertNotIn("incompleteStudy", html.split("<script")[0])
        self.assertEqual(set(data), {"local-run"})
        # a moved copy is byte-identical and still complete
        moved = os.path.join(self.tmp, "elsewhere")
        shutil.copytree(folder, moved)
        self.assertEqual(tree(moved), tree(folder))

    def test_half_cent_prices_keep_their_precision(self):
        tapes, start, end = half_cent_tapes()
        panel = write_panel(os.path.join(self.tmp, "half"), tapes, start, end)
        before = tree(os.path.dirname(panel))
        folder = pr.run(panel, self.out, name="half")
        self.assertEqual(tree(os.path.dirname(panel)), before)
        with open(os.path.join(folder, "shared-portfolio.json"), encoding="utf-8") as f:
            doc = json.load(f)
        fills = doc["strategies"]["buy_and_hold"]["fills"]
        self.assertEqual([(f["symbol"], f["qty"], f["price"]) for f in fills[:2]], [("A", 10, "10.125"), ("B", 10, "20.75")])
        # by hand: 10000 - (101.25 + 1) - (207.50 + 1) = 9689.25; sell 10 A at 10.115 and 10 B at 22.125, two fees
        self.assertEqual(Decimal(fills[1]["cash_after"]), Decimal("9689.25"))
        hand = Decimal("9689.25") + Decimal("101.15") + Decimal("221.25") - 2
        self.assertEqual(hand, Decimal("10009.65"))
        self.assertEqual(Decimal(doc["summary"][0]["ending_cash"]), hand)
        day1 = doc["strategies"]["buy_and_hold"]["days"][0]
        self.assertEqual(Decimal(day1["closing_equity"]), Decimal("9689.25") + Decimal("103.35") + 210)
        day2 = doc["strategies"]["buy_and_hold"]["days"][1]
        self.assertEqual(Decimal(day2["closing_equity"]), Decimal("10004.40"))       # 9689.25 + 100.15 + 215
        momentum = doc["strategies"]["momentum1"]
        sale = [f for f in momentum["fills"] if f["symbol"] == "A" and f["side"] == "sell"][0]
        self.assertEqual((sale["date"], sale["price"]), ("2001-01-19", "10.005"))
        self.assertEqual(Decimal(sale["gross"]), Decimal("-1.200"))    # 10 x (10.005 - 10.125)
        html, data = page_data(folder)
        study = data["local-run"]
        self.assertEqual(study["unit"], "1000")
        hold = study["models"]["buy_hold"]
        self.assertEqual(hold["days"][0]["fills"][0], {"session": "open", "symbol": "A", "shares": 10, "price": "10125", "fee": "1000"})
        self.assertEqual(hold["days"][0]["stocks"][0]["close"], "10335")
        self.assertEqual(hold["days"][-1]["equity"], "10009650")
        for name, model in study["models"].items():
            key = "buy_and_hold" if name == "buy_hold" else name
            for day, saved in zip(model["days"], doc["strategies"][key]["days"]):
                self.assertEqual(Decimal(day["equity"]) / 1000, Decimal(saved["closing_equity"]))
            self.assertEqual(Decimal(model["net"]) / 1000, Decimal(doc["strategies"][key]["summary"]["net"]))

    def test_fractional_cent_buy_and_sale(self):
        # one stock: bought at 600.0125 (ten shares, $6,000.125) and sold at the last close 600.113 ($6,001.130)
        days = ["2001-01-%02d" % d for d in (2, 3, 4, 5, 8, 9, 10, 11, 12, 15, 16, 17)]
        rows = [(d, "600", "600") for d in days[:11]] + [(days[11], "600.0125", "600.113")]
        panel = write_panel(os.path.join(self.tmp, "fraction"), {"Q": rows}, days[11], days[11])
        folder = pr.run(panel, self.out, name="fraction")
        with open(os.path.join(folder, "shared-portfolio.json"), encoding="utf-8") as f:
            doc = json.load(f)
        rows = {r["strategy"]: r for r in doc["summary"]}
        self.assertEqual(Decimal(rows["buy_and_hold"]["ending_cash"]), Decimal("9999.005"))
        self.assertEqual(Decimal(rows["buy_and_hold"]["net"]), Decimal("-0.995"))
        self.assertEqual(Decimal(rows["momentum1"]["ending_cash"]), Decimal("10000"))      # flat warm-up: stays in cash
        buy, sell = doc["strategies"]["buy_and_hold"]["fills"]
        self.assertEqual((buy["price"], sell["price"]), ("600.0125", "600.113"))
        html, data = page_data(folder)
        study = data["local-run"]
        self.assertEqual(study["unit"], "10000")
        hold = study["models"]["buy_hold"]
        self.assertEqual((hold["days"][0]["equity"], hold["net"], hold["gross"], hold["fees"]), ("99990050", "-9950", "10050", "20000"))
        self.assertEqual(study["models"]["momentum1"]["days"][0]["equity"], "100000000")

    def one_share(self, name, close):
        days = ["2001-01-%02d" % d for d in (2, 3, 4, 5, 8, 9, 10, 11, 12, 15, 16, 17)]
        rows = [(d, "6000", "6000") for d in days[:11]] + [(days[11], "6000.125", close)]
        panel = write_panel(os.path.join(self.tmp, name), {"Q": rows}, days[11], days[11])
        folder = pr.run(panel, self.out, name=name)
        with open(os.path.join(folder, "shared-portfolio.json"), encoding="utf-8") as f:
            return json.load(f), page_data(folder)[1]["local-run"]

    def test_extra_trailing_zeroes_preserve_the_same_dashboard(self):
        _, plain = self.one_share("plain", "6001.13")
        _, padded = self.one_share("padded", "6001.13000000")
        self.assertEqual(padded["unit"], plain["unit"])
        self.assertEqual(padded["models"], plain["models"])

    def test_unfilled_quote_keeps_significant_digits_beyond_decimal_context(self):
        quote = "20000.12345678901234567890123456789012345"
        days = ["2001-01-%02d" % n for n in range(1, 13)]
        rows = [(d, "20000", "20000") for d in days[:-1]] + [(days[-1], quote, quote + "000")]
        panel = write_panel(os.path.join(self.tmp, "unfilled"), {"Q": rows}, days[-1], days[-1])
        study = page_data(pr.run(panel, self.out, name="unfilled"))[1]["local-run"]
        self.assertEqual(study["unit"], "1" + "0" * 35)
        for account in study["models"].values():
            day = account["days"][0]
            self.assertEqual(day["fills"], [])
            self.assertEqual(day["pnl"], "0")
            self.assertEqual((day["stocks"][0]["open"], day["stocks"][0]["close"]), (quote.replace(".", ""),) * 2)

    def test_nine_decimal_close_is_accepted_and_exact(self):
        doc, study = self.one_share("nine", "6001.130000001")
        rows = {r["strategy"]: r for r in doc["summary"]}
        self.assertEqual(Decimal(rows["buy_and_hold"]["ending_cash"]), Decimal("9999.005000001"))
        hold = study["models"]["buy_hold"]
        self.assertEqual(study["unit"], "1000000000")
        self.assertEqual(hold["days"][0]["equity"], "9999005000001")
        self.assertEqual(hold["net"], "-994999999")
        self.assertEqual(hold["days"][0]["fills"][1]["price"], "6001130000001")

    def test_very_large_close_keeps_every_digit(self):
        doc, study = self.one_share("large", "100000000000.00000001")
        rows = {r["strategy"]: r for r in doc["summary"]}
        self.assertEqual(Decimal(rows["buy_and_hold"]["ending_cash"]), Decimal("100000003997.87500001"))
        hold = study["models"]["buy_hold"]
        self.assertEqual(study["unit"], "100000000")
        self.assertEqual(hold["days"][0]["equity"], "10000000399787500001")
        self.assertGreater(int(hold["days"][0]["equity"]), 2 ** 53)
        self.assertNotEqual(int(float(hold["days"][0]["equity"])), int(hold["days"][0]["equity"]), "a float could not have carried this")
        self.assertEqual(hold["net"], "9999999399787500001")
        self.assertEqual(hold["days"][0]["stocks"][0]["close"], "10000000000000000001")
        # every amount in the page data is whole-number text
        def amounts(node, key=None):
            if isinstance(node, dict):
                for k, v in node.items():
                    yield from amounts(v, k)
            elif isinstance(node, list):
                for v in node:
                    yield from amounts(v, key)
            elif key in ("cash", "equity", "pnl", "buying_cash", "close", "value", "price", "fee", "net", "gross", "fees", "peak", "low", "fall"):
                yield node
        seen = list(amounts(study["models"]))
        self.assertTrue(seen and all(isinstance(v, str) and re.fullmatch(r"-?\d+", v) for v in seen))

    def test_many_decimals_and_small_prices(self):
        doc, study = self.one_share("tiny", "6000.1234567890123456789")
        self.assertEqual(study["unit"], "1" + "0" * 19)
        self.assertEqual(Decimal(doc["summary"][0]["ending_cash"]), Decimal("9997.9984567890123456789"))
        self.assertEqual(study["models"]["buy_hold"]["days"][0]["equity"], "99979984567890123456789")

    def test_malformed_inputs_leave_nothing_behind(self):
        tapes, start, end = half_cent_tapes()
        cases = {}
        good = write_panel(os.path.join(self.tmp, "good"), tapes, start, end)
        cases["missing file"] = (os.path.join(self.loose, "nowhere.json"), "not a file")
        broken = os.path.join(self.loose, "broken.json")
        with open(broken, "w") as f:
            f.write("{not json")
        cases["not json"] = (broken, "cannot read the stock list")
        empty = os.path.join(self.loose, "empty.json")
        with open(empty, "w") as f:
            json.dump({"matches": []}, f)
        cases["no stocks"] = (empty, "no stocks")
        bad = {k: list(v) for k, v in tapes.items()}
        bad["A"][3] = (bad["A"][3][0], "ten", "10")
        cases["bad price"] = (write_panel(os.path.join(self.tmp, "badprice"), bad, start, end), "A")
        neg = {k: list(v) for k, v in tapes.items()}
        neg["B"][12] = (neg["B"][12][0], "-5", "21")
        cases["negative price"] = (write_panel(os.path.join(self.tmp, "neg"), neg, start, end), "B")
        short2 = {"A": tapes["A"], "B": tapes["B"][:12] + tapes["B"][13:]}
        cases["one calendar"] = (write_panel(os.path.join(self.tmp, "short2"), short2, start, end), "same sessions")
        warm = {k: v[5:] for k, v in tapes.items()}
        cases["warm-up too short"] = (write_panel(os.path.join(self.tmp, "warm"), warm, start, end), "warm-up")
        tampered = write_panel(os.path.join(self.tmp, "tampered"), tapes, start, end)
        with open(os.path.join(self.tmp, "tampered", "tapes", "A.csv"), "a") as f:
            f.write("2001-01-22,11,11\n")
        cases["digest"] = (tampered, "digest differs")
        missing = write_panel(os.path.join(self.tmp, "gone"), tapes, start, end)
        os.remove(os.path.join(self.tmp, "gone", "tapes", "B.csv"))
        cases["missing tape"] = (missing, "cannot read")
        for label, (panel, text) in cases.items():
            with self.subTest(label):
                with self.assertRaises(pr.RunProblem) as caught:
                    pr.run(panel, self.out)
                self.assertIn(text, str(caught.exception))
                self.assertEqual(os.listdir(self.out), [], "a failed run left something behind")
        with self.assertRaisesRegex(pr.RunProblem, "existing destination"):
            pr.run(good, os.path.join(self.tmp, "no-such-folder"))
        with self.assertRaisesRegex(pr.RunProblem, "inside the panel"):
            pr.run(good, os.path.join(self.tmp, "good", "tapes"))
        with self.assertRaisesRegex(pr.RunProblem, "inside the panel"):
            pr.run(good, os.path.join(self.tmp, "good"))
        self.assertEqual(sorted(os.listdir(os.path.join(self.tmp, "good"))), ["inputs.json", "tapes"])
        with self.assertRaisesRegex(pr.RunProblem, "run name"):
            pr.run(good, self.out, name="..\\up")
        self.assertEqual(os.listdir(self.out), [])

    def test_missing_dashboard_sources_fail_before_anything_is_kept(self):
        with self.assertRaisesRegex(pr.RunProblem, "dashboard source"):
            pr.run(pr.EXAMPLE_PANEL, self.out, sources=os.path.join(self.tmp, "none"))
        self.assertEqual(os.listdir(self.out), [])

    def test_runs_are_never_overwritten(self):
        import datetime
        at = datetime.datetime(2026, 1, 2, 3, 4, 5)
        first = pr.run(pr.EXAMPLE_PANEL, self.out, now=at)
        second = pr.run(pr.EXAMPLE_PANEL, self.out, now=at)
        third = pr.run(pr.EXAMPLE_PANEL, self.out, now=at)
        self.assertEqual([os.path.basename(p) for p in (first, second, third)],
                         ["shared-run-20260102-030405", "shared-run-20260102-030405-2", "shared-run-20260102-030405-3"])
        kept = tree(first)
        with self.assertRaisesRegex(pr.RunProblem, "never overwritten"):
            pr.run(pr.EXAMPLE_PANEL, self.out, name="shared-run-20260102-030405")
        self.assertEqual(tree(first), kept)
        # same content apart from the run's own name in the page note
        a, b = tree(first), tree(second)
        self.assertEqual({k: v for k, v in a.items() if k != pr.DASHBOARD}, {k: v for k, v in b.items() if k != pr.DASHBOARD})
        again = pr.run(pr.EXAMPLE_PANEL, self.loose, name="shared-run-20260102-030405")
        self.assertEqual(tree(again), kept, "the same panel and run name must give the same bytes")

    def test_simultaneous_runs_get_separate_complete_folders(self):
        import datetime
        at = datetime.datetime(2026, 1, 2, 3, 4, 5)
        results, errors = [], []

        def go():
            try:
                results.append(pr.run(pr.EXAMPLE_PANEL, self.out, now=at))
            except Exception as e:                 # pragma: no cover
                errors.append(e)

        threads = [threading.Thread(target=go) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(set(results)), 8)
        self.assertEqual(sorted(os.listdir(self.out)), sorted(os.path.basename(r) for r in results))
        for folder in results:
            self.assertEqual(sorted(os.listdir(folder)), sorted(pr.ENGINE_FILES + (pr.DASHBOARD,)))

    def test_repeated_clicks_start_one_run(self):
        gate, calls, done = threading.Event(), [], []

        def slow(panel, destination):
            calls.append(panel)
            gate.wait(10)
            return pr.run(panel, destination)

        runner = pr.Runner(slow)
        finished = threading.Event()
        started = [runner.start(pr.EXAMPLE_PANEL, self.out, lambda folder, error: (done.append((folder, error)), finished.set()))
                   for _ in range(5)]
        self.assertEqual(started, [True, False, False, False, False])
        self.assertTrue(runner.busy)
        gate.set()
        self.assertTrue(finished.wait(20))
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(os.listdir(self.out)), 1)
        self.assertIsNone(done[0][1])
        for _ in range(100):
            if not runner.busy:
                break
            time.sleep(0.01)
        # a failure is reported, leaves nothing, and the window can run again
        finished.clear()
        self.assertTrue(pr.Runner().start(os.path.join(self.loose, "missing.json"), self.out,
                                          lambda folder, error: (done.append((folder, error)), finished.set())))
        self.assertTrue(finished.wait(20))
        self.assertIsNone(done[1][0])
        self.assertIn("not a file", done[1][1])
        self.assertEqual(len(os.listdir(self.out)), 1)
        finished.clear()
        self.assertTrue(runner.start(pr.EXAMPLE_PANEL, self.out, lambda folder, error: (done.append((folder, error)), finished.set())))
        self.assertTrue(finished.wait(20))
        self.assertEqual(len(os.listdir(self.out)), 2)

    def test_unexpected_error_is_reported_not_raised(self):
        def boom(panel, destination):
            raise ZeroDivisionError("x")
        got, finished = [], threading.Event()
        pr.Runner(boom).start("p", "d", lambda folder, error: (got.append((folder, error)), finished.set()))
        self.assertTrue(finished.wait(10))
        self.assertIsNone(got[0][0])
        self.assertIn("nothing was saved", got[0][1])

    def test_write_failure_is_cleaned_up(self):
        real = pr.prepare

        def partial(panel, sources=None, label="", origin=None):
            files = real(panel, sources, label, origin)
            del files["report.md"]                   # makes the writer fail part way through
            return files

        pr.prepare = partial
        try:
            with self.assertRaises(KeyError):
                pr.run(pr.EXAMPLE_PANEL, self.out)
        finally:
            pr.prepare = real
        self.assertEqual(os.listdir(self.out), [])

    def test_command(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pr.main(["--example", "--out", self.out, "--name", "cli"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("momentum1     ending balance $8996", out.getvalue())
        self.assertIn("buy_and_hold  ending balance $9246", out.getvalue())
        self.assertTrue(os.path.isfile(os.path.join(self.out, "cli", pr.DASHBOARD)))
        for args, text in ((["--example", "--out", self.out, "--name", "cli"], "never overwritten"),
                           (["--panel", "nope.json", "--out", self.out], "not a file"),
                           (["--out", self.out], "exactly one of --panel FILE, --example or --prices FOLDER"),
                           (["--example", "--panel", "x", "--out", self.out], "exactly one of --panel FILE"),
                           (["--example", "--start", "2001-01-17", "--out", self.out], "belong to --prices FOLDER"),
                           (["--example", "--out", os.path.join(self.tmp, "absent")], "existing destination")):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(pr.main(args), 2)
            self.assertIn("STOPPED: ", err.getvalue())
            self.assertIn(text, err.getvalue())
        self.assertEqual(os.listdir(self.out), ["cli"])

    def test_simulator_defaults_are_untouched(self):
        self.assertEqual((str(sp.DEFAULT_CASH), str(sp.DEFAULT_FEE), sp.DEFAULT_CAP), ("10000", "1", 10))

    def test_price_source_follows_the_manifest_used_for_trading(self):
        from unittest.mock import patch
        tapes, start, end = half_cent_tapes()
        panel = write_panel(os.path.join(self.loose, "source"), tapes, start, end)
        with open(panel, encoding="utf8") as stream:
            manifest = json.load(stream)
        with open(panel, "w", encoding="utf8") as stream:
            json.dump(dict(manifest, synthetic=True), stream)
        simulator = sp.run_portfolio

        def simulate(*args, **kwargs):
            with open(panel, "w", encoding="utf8") as stream:
                json.dump(manifest, stream)
            return simulator(*args, **kwargs)

        with patch.object(sp, "run_portfolio", simulate):
            folder = pr.run(panel, self.out, name="source-snapshot")
        _, data = page_data(folder)
        self.assertIn(pr.INVENTED, data["local-run"]["local"])


if __name__ == "__main__":
    unittest.main()

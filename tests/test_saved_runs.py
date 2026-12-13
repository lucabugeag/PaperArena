"""The saved-run list: best candidate, ties, losing cases, bad folders, and that nothing is ever written."""
import contextlib
import csv
import io
import json
import os
import shutil
import tempfile
import unittest
from decimal import Decimal

from paperarena import portfolio_run as pr
from paperarena import saved_runs as sr

from tests.portfolio_fixtures import half_cent_tapes, price_folder, state, write_panel


class Money(unittest.TestCase):
    def test_every_digit_is_kept(self):
        for value, plain, signed in (("0", "$0.00", "$0.00"), ("-1004", "-$1,004.00", "-$1,004.00"), ("9.65", "$9.65", "+$9.65"),
                                     ("0.995", "$0.995", "+$0.995"), ("-0.994999999", "-$0.994999999", "-$0.994999999"),
                                     ("99999993997.87500001", "$99,999,993,997.87500001", "+$99,999,993,997.87500001"),
                                     ("1E+3", "$1,000.00", "+$1,000.00"), ("12.50", "$12.50", "+$12.50"), ("7.1", "$7.10", "+$7.10")):
            self.assertEqual(sr.money(Decimal(value)), plain)
            self.assertEqual(sr.money(Decimal(value), True), signed)


class SavedRuns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "runs")
        os.mkdir(self.out)
        self.example = pr.run(pr.EXAMPLE_PANEL, self.out, name="example")

    def made_up(self, name, holding, momentum1, sma5, breakout10):
        """A copy of the example run whose two summary files are given these nets, consistently."""
        folder = os.path.join(self.out, name)
        shutil.copytree(self.example, folder)
        nets = {"buy_and_hold": holding, "momentum1": momentum1, "sma5": sma5, "breakout10": breakout10}
        path = os.path.join(folder, "shared-portfolio.json")
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        for row in doc["summary"]:
            row["net"] = nets[row["strategy"]]
            row["ending_cash"] = str(Decimal(row["starting_cash"]) + Decimal(row["net"]))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        path = os.path.join(folder, "summary.csv")
        with open(path, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        for row in rows:
            row["net"] = nets[row["strategy"]]
        with open(path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        return folder

    def one(self, folder):
        return sr.describe(folder)

    def test_real_runs_three_way_tie_behind_holding(self):
        run = self.one(self.example)                 # the hand exercise: candidates $8,996, holding $9,246
        self.assertEqual((run["name"], run["first"], run["last"], run["stocks"], run["source"]),
                         ("example", "2001-01-17", "2001-01-18", 2, "prepared panel"))
        self.assertEqual(run["best"], ["momentum1", "sma5", "breakout10"])
        self.assertEqual((run["net"], run["holding_net"], run["difference"]), (Decimal("-1004"), Decimal("-754"), Decimal("-250")))
        self.assertEqual((run["tie"], run["result"], run["against_holding"]), (True, "loss", "behind"))
        self.assertEqual(sr.cells(run), ("example", "2001-01-17 to 2001-01-18", "2", "three-way tie: momentum1, sma5, breakout10",
                                         "-$1,004.00 (loss)", "-$250.00 (behind holding)"))
        text = sr.verdict(run)
        for part in ("All three candidates tie", "Each lost $1,004.00 after fees", "$250.00 less than holding",
                     "holding: -$754.00", "no candidate beat holding"):
            self.assertIn(part, text)

    def test_real_runs_from_a_panel_and_from_a_csv_folder(self):
        tapes, start, end = half_cent_tapes()
        panel = write_panel(os.path.join(self.tmp, "half"), tapes, start, end)
        half = self.one(pr.run(panel, self.out, name="half"))
        with open(os.path.join(self.out, "half", "shared-portfolio.json"), encoding="utf-8") as f:
            nets = {r["strategy"]: Decimal(r["net"]) for r in json.load(f)["summary"]}
        best = max(nets[c] for c in sr.CANDIDATES)
        self.assertEqual(half["best"], [c for c in sr.CANDIDATES if nets[c] == best])
        self.assertEqual((half["net"], half["difference"]), (best, best - nets["buy_and_hold"]))
        self.assertEqual(half["nets"], nets)
        self.assertEqual((half["first"], half["last"], half["stocks"]), (start, end, 2))
        folder = pr.run_folder(price_folder(os.path.join(self.tmp, "prices")), "2001-01-17", "2001-01-18", self.out, name="from-csv")
        csv_run = self.one(folder)
        self.assertEqual((csv_run["source"], csv_run["net"], csv_run["difference"]), ("CSV folder", Decimal("-1004"), Decimal("-250")))
        self.assertIn("from a CSV folder", sr.verdict(csv_run))
        found = sr.scan(self.out)
        self.assertEqual(sorted(r["name"] for r in found["runs"]), ["example", "from-csv", "half"])
        self.assertEqual(found["skipped"], [])                           # the kept panel folder is inside a run, not a child here

    def test_winner_ties_and_losing_cases(self):
        cases = (
            # name, holding, m1, sma5, b10 -> best, net cell, gap cell, words
            ("ahead", "100", "250.5", "-3", "0", ["momentum1"], "+$250.50 (profit)", "+$150.50 (ahead of holding)",
             ("Best candidate: momentum1.", "It made $250.50 after fees.", "$150.50 more than holding")),
            ("pair", "10", "5", "42.125", "42.125", ["sma5", "breakout10"], "+$42.125 (profit)", "+$32.125 (ahead of holding)",
             ("Two candidates tie for best: sma5 and breakout10.", "Each made $42.125 after fees.")),
            ("pair-first-last", "0", "7", "6.99", "7.00", ["momentum1", "breakout10"], "+$7.00 (profit)", "+$7.00 (ahead of holding)",
             ("momentum1 and breakout10",)),
            ("best-loss-still-ahead", "-500", "-20", "-20.01", "-300", ["momentum1"], "-$20.00 (loss)", "+$480.00 (ahead of holding)",
             ("It lost $20.00 after fees.", "$480.00 more than holding", "holding: -$500.00")),
            ("profit-but-behind", "900", "1", "2", "3", ["breakout10"], "+$3.00 (profit)", "-$897.00 (behind holding)",
             ("It made $3.00 after fees.", "$897.00 less than holding", "no candidate beat holding")),
            ("level", "12.34", "12.34", "1", "-1", ["momentum1"], "+$12.34 (profit)", "$0.00 (level with holding)",
             ("That equals holding the same stocks", "no candidate beat holding")),
            ("flat", "-0.995", "0", "0", "0", ["momentum1", "sma5", "breakout10"], "$0.00 (break-even)", "+$0.995 (ahead of holding)",
             ("All three candidates tie", "Each broke even after fees ($0.00).")),
            ("tiny", "0", "0.000000001", "0.000000002", "0", ["sma5"], "+$0.000000002 (profit)", "+$0.000000002 (ahead of holding)", ()),
            ("huge", "99999993997.87500001", "0", "99999993997.87500002", "1", ["sma5"], "+$99,999,993,997.87500002 (profit)",
             "+$0.00000001 (ahead of holding)", ()),
        )
        for name, holding, m1, sma, b10, best, net_cell, gap_cell, words in cases:
            run = self.one(self.made_up(name, holding, m1, sma, b10))
            self.assertEqual(run["best"], best, name)
            cells = sr.cells(run)
            self.assertEqual((cells[4], cells[5]), (net_cell, gap_cell), name)
            self.assertEqual(run["tie"], len(best) > 1)
            self.assertEqual(run["difference"], Decimal(max(m1, sma, b10, key=Decimal)) - Decimal(holding))
            for part in words:
                self.assertIn(part, sr.verdict(run), name)
        self.assertEqual(sr.cells(self.one(os.path.join(self.out, "pair")))[3], "tie: sma5 and breakout10")
        self.assertEqual(sr.cells(self.one(os.path.join(self.out, "ahead")))[3], "momentum1")

    def test_invalid_incomplete_and_out_of_scope_folders_are_set_aside_untouched(self):
        def broken(name, change):
            folder = os.path.join(self.out, name)
            shutil.copytree(self.example, folder)
            change(folder)

        def rewrite(folder, edit):
            path = os.path.join(folder, "shared-portfolio.json")
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
            edit(doc)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(doc, f)

        def write(folder, name, text):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write(text)

        broken("no-dashboard", lambda f: os.remove(os.path.join(f, pr.DASHBOARD)))
        broken("no-fills", lambda f: os.remove(os.path.join(f, "fills.csv")))
        broken("not-json", lambda f: write(f, "shared-portfolio.json", "{half a file"))
        broken("a-list", lambda f: write(f, "shared-portfolio.json", "[1, 2]"))
        broken("other-schema", lambda f: rewrite(f, lambda d: d.update(schema="something/else")))
        broken("nan-net", lambda f: rewrite(f, lambda d: d["summary"][1].update(net="NaN")))
        broken("number-net", lambda f: rewrite(f, lambda d: d["summary"][1].update(net=5)))
        broken("edited-json", lambda f: rewrite(f, lambda d: d["summary"][2].update(net="50", ending_cash="10050")))
        broken("cash-mismatch", lambda f: rewrite(f, lambda d: d["summary"][2].update(ending_cash="1")))
        broken("three-rows", lambda f: rewrite(f, lambda d: d["summary"].pop()))
        broken("no-dates", lambda f: rewrite(f, lambda d: d.pop("sessions")))
        broken("no-stocks", lambda f: rewrite(f, lambda d: d.update(symbols=[])))
        broken("empty-csv", lambda f: write(f, "summary.csv", ""))
        broken("dashboard-is-a-folder", lambda f: (os.remove(os.path.join(f, pr.DASHBOARD)), os.mkdir(os.path.join(f, pr.DASHBOARD))))
        os.mkdir(os.path.join(self.out, "empty"))
        os.mkdir(os.path.join(self.out, ".paperarena-run-working-abc"))           # a hidden working folder is not mentioned
        shutil.copytree(self.example, os.path.join(self.out, "empty", "nested-run"))   # below a child: out of scope
        with open(os.path.join(self.out, "notes.txt"), "w") as f:
            f.write("a file, not a run")
        outside = os.path.join(self.tmp, "outside")
        shutil.copytree(self.example, outside)
        try:
            os.symlink(outside, os.path.join(self.out, "link-to-outside"), target_is_directory=True)
        except (OSError, NotImplementedError):
            pass
        before, outside_before = state(self.out), state(outside)
        found = sr.scan(self.out)
        again = sr.scan(self.out)
        self.assertEqual((before, outside_before), (state(self.out), state(outside)))     # nothing written or touched
        self.assertEqual([r["name"] for r in found["runs"]], ["example"])
        self.assertEqual([r["name"] for r in again["runs"]], ["example"])
        skipped = dict(found["skipped"])
        self.assertEqual(sorted(skipped), sorted(["no-dashboard", "no-fills", "not-json", "a-list", "other-schema", "nan-net", "number-net",
                                                  "edited-json", "cash-mismatch", "three-rows", "no-dates", "no-stocks", "empty-csv",
                                                  "dashboard-is-a-folder", "empty"]))
        self.assertNotIn("link-to-outside", skipped)
        for name, part in (("no-dashboard", "incomplete: missing dashboard.html"), ("no-fills", "incomplete: missing fills.csv"),
                           ("empty", "incomplete: missing shared-portfolio.json"), ("not-json", "cannot be read"),
                           ("a-list", "not a shared-cash run"), ("other-schema", "not a shared-cash run"),
                           ("nan-net", "not a number"), ("number-net", "has no net"),
                           ("edited-json", "summary.csv and shared-portfolio.json disagree about sma5"),
                           ("cash-mismatch", "ending cash less starting cash"), ("three-rows", "exactly buy_and_hold and the three"),
                           ("no-dates", "no scored date range"), ("no-stocks", "no stock list"), ("empty-csv", "disagree"),
                           ("dashboard-is-a-folder", "incomplete: missing dashboard.html")):
            self.assertIn(part, skipped[name], name)
        lines = "\n".join(sr.listing(found))
        self.assertIn("not listed: no-fills (incomplete: missing fills.csv)", lines)
        self.assertNotIn("nested-run", lines)
        self.assertNotIn(".paperarena", lines)

    def test_missing_or_empty_parent(self):
        for parent in (os.path.join(self.tmp, "absent"), "", os.path.join(self.example, "summary.csv")):
            found = sr.scan(parent)
            self.assertIn("was not found", found["problem"])
            self.assertEqual((found["runs"], found["skipped"]), ([], []))
        self.assertEqual(os.listdir(self.tmp), ["runs"])                  # asking about a missing folder did not create it
        empty = os.path.join(self.tmp, "nothing")
        os.mkdir(empty)
        self.assertIn("No complete saved runs here.", sr.listing(sr.scan(empty)))

    def test_newest_first_and_find(self):
        older = self.made_up("older", "0", "1", "2", "3")
        newer = self.made_up("newer", "0", "3", "2", "1")
        for folder, when in ((self.example, 3000), (older, 1000), (newer, 2000)):
            os.utime(os.path.join(folder, pr.DASHBOARD), (when, when))
        found = sr.scan(self.out)
        self.assertEqual([r["name"] for r in found["runs"]], ["example", "newer", "older"])
        self.assertEqual(sr.find(found, "newer")["best"], ["momentum1"])
        self.assertIsNone(sr.find(found, "absent"))

    def test_command_lists_and_refuses(self):
        self.made_up("ahead", "100", "250.5", "-3", "0")
        before = state(self.out)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(pr.main(["--list", self.out]), 0)
        self.assertIn("ahead  2001-01-17 to 2001-01-18  2  momentum1  +$250.50 (profit)  +$150.50 (ahead of holding)", out.getvalue())
        self.assertIn("example  2001-01-17 to 2001-01-18  2  three-way tie: momentum1, sma5, breakout10  -$1,004.00 (loss)  "
                      "-$250.00 (behind holding)", out.getvalue())
        for args, text in ((["--list", os.path.join(self.tmp, "absent")], "was not found"),
                           (["--list", self.out, "--example"], "used on its own"),
                           (["--list", self.out, "--out", self.out], "used on its own"),
                           (["--example"], "give --out FOLDER")):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(pr.main(args), 2)
            self.assertIn("STOPPED: ", err.getvalue())
            self.assertIn(text, err.getvalue())
        self.assertEqual(before, state(self.out))


if __name__ == "__main__":
    unittest.main()

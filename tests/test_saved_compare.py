"""Two saved runs side by side: own-run figures, the price fingerprint, exact decimals, and that nothing is written."""
import contextlib
import csv
import io
import json
import os
import shutil
import tempfile
import unittest

from paperarena import portfolio_run as pr
from paperarena import saved_compare as sc
from paperarena.saved_runs import NotARun

from tests.portfolio_fixtures import panel, state

QUIET = [("100", "100")] * 14                        # 11 warm-up sessions, then three scored


def edit(folder, change):
    path = os.path.join(folder, "shared-portfolio.json")
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    change(doc)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f)


class Compare(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "runs")
        os.mkdir(self.out)

    def saved(self, name, symbol="TEACH", quotes=QUIET):
        return pr.run(panel(self.tmp, name + " input", symbol, quotes), self.out, name=name)

    def test_example_by_hand_and_nothing_written(self):
        # the two-stock exercise: holding ends at $9,246 and each candidate at $8,996 from $10,000, four $1 orders each
        a = pr.run(pr.EXAMPLE_PANEL, self.out, name="first")
        b = pr.run(pr.EXAMPLE_PANEL, self.out, name="second")
        before = state(self.out)
        result = sc.compare(a, b)
        self.assertEqual(result["history"], sc.SAME)
        self.assertFalse(result["same_folder"])
        self.assertEqual(sc.cells(result, "buy_and_hold"), ("Buy and hold",) + ("-$754.00 (loss)", "$4.00", "the benchmark") * 2)
        for name, friendly in (("momentum1", "One-day momentum"), ("sma5", "Five-close average"), ("breakout10", "Ten-close breakout")):
            self.assertEqual(sc.cells(result, name), (friendly,) + ("-$1,004.00 (loss)", "$4.00", "-$250.00 (behind)") * 2)
        text = "\n".join(sc.lines(result))
        for part in ("Run A: first (from a prepared panel)", "Run B: second", "Scored 2001-01-17 to 2001-01-18; warm-up 2001-01-02 to 2001-01-16",
                     "2 stocks (A, B); starting capital $10,000.00 for each strategy", "Price history: the same."):
            self.assertIn(part, text)
        self.assertEqual(before, state(self.out))
        self.assertTrue(sc.compare(a, a)["same_folder"])
        self.assertIn("same saved run", sc.history_text(sc.compare(a, a)))

    def test_fingerprint_tells_prices_apart_when_results_are_equal(self):
        original = self.saved("original")
        spelled = self.saved("spelled", quotes=[("100.000", "100.0")] * 14)
        scored = self.saved("scored open", quotes=QUIET[:12] + [("101", "100")] + QUIET[13:])
        warm = self.saved("warm-up open", quotes=[("99.99", "100")] + QUIET[1:])
        other = self.saved("other stock", symbol="OTHER")
        same = sc.compare(original, spelled)
        self.assertEqual(same["history"], sc.SAME)                       # equal prices however they were written
        self.assertEqual(same["a"]["strategies"], same["b"]["strategies"])
        for folder in (scored, warm, other):
            result = sc.compare(original, folder)
            self.assertEqual(result["history"], sc.DIFFERENT)
            self.assertEqual(result["a"]["strategies"], result["b"]["strategies"])     # equal outcomes all the same
            self.assertIn("happen to be equal, but they come from different prices", sc.history_text(result))
        self.assertEqual(len({sc.load(f)["fingerprint"] for f in (original, spelled, scored, warm, other)}), 4)

    def test_missing_or_malformed_fingerprint_is_unknown(self):
        a = self.saved("a")
        b = self.saved("b")
        edit(b, lambda doc: doc.pop("used_rows_sha256"))
        result = sc.compare(a, b)
        self.assertEqual(result["history"], sc.UNKNOWN)
        self.assertIn("Price history: unknown. Run B has no price fingerprint", sc.history_text(result))
        self.assertIn("  Price fingerprint: unknown", sc.side_lines("B", result["b"]))
        for bad in ("", "abc", "g" * 64, 12, None, "0" * 63):
            edit(a, lambda doc: doc.__setitem__("used_rows_sha256", bad))
            result = sc.compare(a, b)
            self.assertEqual(result["history"], sc.UNKNOWN)
            self.assertIn("Run A and run B", sc.history_text(result))
        edit(a, lambda doc: doc.__setitem__("used_rows_sha256", "AB" * 32))        # case does not matter
        edit(b, lambda doc: doc.__setitem__("used_rows_sha256", "ab" * 32))
        self.assertEqual(sc.compare(a, b)["history"], sc.SAME)

    def test_fractions_of_a_cent_stay_exact_and_runs_stay_separate(self):
        # one share bought at 6000.125 and sold at 6001.130000001 with two $1 fees: -0.994999999 exactly
        tiny = self.saved("tiny", quotes=[("6000", "6000")] * 11 + [("6000.125", "6001.130000001")])
        flat = self.saved("flat")
        result = sc.compare(tiny, flat)
        self.assertEqual(sc.cells(result, "buy_and_hold"),
                         ("Buy and hold", "-$0.994999999 (loss)", "$2.00", "the benchmark", "-$2.00 (loss)", "$2.00", "the benchmark"))
        self.assertEqual(sc.cells(result, "momentum1"),
                         ("One-day momentum", "$0.00 (break-even)", "$0.00", "+$0.994999999 (ahead)", "$0.00 (break-even)", "$0.00", "+$2.00 (ahead)"))
        self.assertEqual(result["history"], sc.DIFFERENT)
        self.assertNotIn("happen to be equal", sc.history_text(result))
        self.assertIn("Scored 2001-01-12 to 2001-01-12", "\n".join(sc.side_lines("A", result["a"])))
        self.assertIn("Scored 2001-01-12 to 2001-01-14", "\n".join(sc.side_lines("B", result["b"])))

    def test_moved_replaced_and_broken_reports(self):
        a = self.saved("a")
        b = self.saved("b", quotes=[("6000", "6000")] * 11 + [("6000.125", "6001.130000001")])
        result = sc.compare(a, b)
        self.assertEqual(sc.unchanged(result["a"]), result["a"])
        with self.assertRaises(NotARun) as caught:
            sc.compare(a, os.path.join(self.out, "absent"))
        self.assertEqual(caught.exception.which, "b")
        with self.assertRaises(NotARun) as caught:
            sc.compare(os.path.join(self.out, "absent"), b)
        self.assertEqual(caught.exception.which, "a")
        # replaced by another complete report at the same path
        away = os.path.join(self.tmp, "away")
        shutil.move(a, away)
        with self.assertRaises(NotARun):
            sc.unchanged(result["a"])
        shutil.copytree(b, a)
        self.assertIsNone(sc.unchanged(result["a"]))
        self.assertEqual(sc.compare(a, b)["history"], sc.SAME)
        # the two summary files of a run must still agree
        edit(a, lambda doc: doc["summary"][0].__setitem__("fees", "many"))
        with self.assertRaises(NotARun):
            sc.load(a)
        self.assertFalse(os.path.exists(os.path.join(self.out, "absent")))

    def test_starting_capital_that_differs_is_spelled_out(self):
        a = self.saved("a")
        side = sc.load(a)
        self.assertEqual(sc.capital_text(side), "$10,000.00 for each strategy")
        side["starting_cash"] = None
        self.assertIn("differs by strategy: Buy and hold $10,000.00", sc.capital_text(side))

    def test_conflicting_fee_and_capital_records_name_the_affected_side(self):
        original, changed = self.saved("original"), self.saved("changed")
        edit(changed, lambda doc: next(r for r in doc["summary"] if r["strategy"] == "buy_and_hold").update(fees="97"))
        with self.assertRaisesRegex(NotARun, "summary.csv.*fees") as error:
            sc.compare(original, changed)
        self.assertEqual(error.exception.which, "b")
        csv_path = os.path.join(changed, "summary.csv")
        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        next(r for r in rows if r["strategy"] == "buy_and_hold")["fees"] = "97"
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        with self.assertRaisesRegex(NotARun, "fills.csv.*fees"):
            sc.load(changed)
        edit(original, lambda doc: next(r for r in doc["summary"] if r["strategy"] == "buy_and_hold").update(
            starting_cash="11000", ending_cash="10998"))
        with self.assertRaisesRegex(NotARun, "starting_cash"):
            sc.load(original)

    def test_command_line(self):
        a = self.saved("a")
        b = self.saved("b", symbol="OTHER")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(sc.main([a, b]), 0)
            self.assertEqual(sc.main([a, os.path.join(self.out, "absent")]), 1)
            self.assertEqual(sc.main([a]), 2)
        self.assertIn("Price history: different.", out.getvalue())
        self.assertIn("  A: net -$2.00 (loss); fees $2.00; against its own holding: the benchmark", out.getvalue())
        self.assertIn("absent is not a complete saved run", err.getvalue())


if __name__ == "__main__":
    unittest.main()

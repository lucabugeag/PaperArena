"""--verify: a saved shared run against a replay of its panel. Reads only; names what disagrees."""
import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from paperarena import portfolio_run as pr
from paperarena import portfolio_verify as pv
from paperarena import saved_runs

from tests.portfolio_fixtures import EXAMPLE, half_cent_tapes, page_data, price_folder, tree, write_panel

EXAMPLE_PANEL = os.path.join(EXAMPLE, "inputs.json")
DAYS = ["2001-01-%02d" % d for d in (2, 3, 4, 5, 8, 9, 10, 11, 12, 15, 16, 17, 18, 19)]


def stamps(folder):
    """Every entry's name, size and modification time: a read must leave all of them alone."""
    out = {}
    for base, dirs, names in os.walk(folder):
        for name in dirs + names:
            path = os.path.join(base, name)
            info = os.stat(path)
            out[os.path.relpath(path, folder)] = (info.st_size if os.path.isfile(path) else None, info.st_mtime_ns)
    return out


def rewrite(path, change):
    with open(path, "rb") as f:
        data = f.read()
    new = change(data)
    assert new != data, "the test's change did nothing to %s" % path
    with open(path, "wb") as f:
        f.write(new)


def edit_page(folder, change, block="portfolioData"):
    """Change the run data embedded in the saved dashboard and leave the rest of the page alone."""
    path = os.path.join(folder, pr.DASHBOARD)
    with open(path, encoding="utf-8", newline="") as f:
        html = f.read()
    found = re.search(r'(<script id="%s" type="application/json">)(.*?)(</script>)' % block, html, re.S)
    data = json.loads(found.group(2))
    change(data["local-run"] if block == "portfolioData" else data)
    text = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(html[:found.start(2)] + text + html[found.end(2):])


def states(result):
    return {name: state for name, state, _ in result["files"]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "runs")
        os.mkdir(self.out)

    def example(self, name="ex"):
        return pr.run(EXAMPLE_PANEL, self.out, name=name)

    def folder_run(self, name="mine"):
        prices = os.path.join(self.tmp, "prices-" + name)
        price_folder(prices)
        return pr.run_folder(prices, "2001-01-17", "2001-01-18", self.out, name=name)

    def panel(self, name, tapes, start, end):
        return write_panel(os.path.join(self.tmp, name), tapes, start, end)


class Verify(Base):
    def test_prepared_run_needs_its_panel_and_then_verifies(self):
        folder = self.example()
        result = pv.verify(folder)
        self.assertEqual(result["code"], pv.CANNOT)
        text = "\n".join(result["lines"])
        self.assertIn("--panel", text)
        self.assertIn("prepared panel", text)
        self.assertIn("tapes/A.csv", text)                       # the recorded price files help find the right panel
        self.assertTrue(pv.needs_panel(folder))
        result = pv.verify(folder, EXAMPLE_PANEL)
        self.assertEqual((result["code"], result["status"], result["panel_source"]), (pv.VERIFIED, "VERIFIED", "given"))
        self.assertEqual(states(result), {n: "matches" for n in pr.ENGINE_FILES + (pr.DASHBOARD,)})
        self.assertEqual(result["disagree"], [])
        self.assertIn("byte for byte", result["dashboard"]["page"])

    def test_csv_folder_run_uses_its_kept_panel(self):
        folder = self.folder_run()
        self.assertFalse(pv.needs_panel(folder))
        result = pv.verify(folder)
        self.assertEqual((result["code"], result["panel_source"]), (pv.VERIFIED, "kept"))
        self.assertEqual(result["panel"], os.path.join(folder, "panel", "inputs.json"))
        self.assertEqual(len(result["files"]), 8)

    def test_nothing_is_written_whatever_the_outcome(self):
        folder, kept = self.example(), self.folder_run()
        other = self.panel("other", *half_cent_tapes())
        watched = [self.out, EXAMPLE, os.path.dirname(other)]
        for run in (folder, kept):                               # also a damaged run: no repair
            rewrite(os.path.join(run, "fills.csv"), lambda d: d.replace(b",1,", b",2,", 1))
        before = [(tree(w), stamps(w)) for w in watched]
        listing = sorted(os.listdir(self.tmp))
        codes = [pv.verify(folder)["code"], pv.verify(folder, EXAMPLE_PANEL)["code"], pv.verify(kept)["code"],
                 pv.verify(folder, other)["code"], pv.verify(folder, os.path.join(self.tmp, "nowhere.json"))["code"]]
        self.assertEqual(codes, [pv.CANNOT, pv.DIFFERS, pv.DIFFERS, pv.WRONG_PANEL, pv.CANNOT])
        self.assertEqual([(tree(w), stamps(w)) for w in watched], before)
        self.assertEqual(sorted(os.listdir(self.tmp)), listing)

    def test_each_of_the_seven_files_is_checked_and_named(self):
        folder = self.example()
        for name in pr.ENGINE_FILES:
            path = os.path.join(folder, name)
            with open(path, "rb") as f:
                original = f.read()
            for label, change in (("changed", lambda d: d.replace(b"1", b"7", 1)), ("truncated", lambda d: d[:-9]),
                                  ("extended", lambda d: d + b"extra\n")):
                with self.subTest(file=name, how=label):
                    rewrite(path, change)
                    result = pv.verify(folder, EXAMPLE_PANEL)
                    self.assertEqual(result["code"], pv.DIFFERS)
                    self.assertEqual(result["disagree"], [name])
                    self.assertEqual(states(result)[name], "differs")
                    self.assertIn(name, result["lines"][0])
                    self.assertTrue(dict((n, d) for n, _, d in result["files"])[name])
            os.remove(path)
            result = pv.verify(folder, EXAMPLE_PANEL)
            self.assertEqual((result["code"], result["disagree"], states(result)[name]), (pv.DIFFERS, [name], "missing"))
            with open(path, "wb") as f:
                f.write(original)
        self.assertEqual(pv.verify(folder, EXAMPLE_PANEL)["code"], pv.VERIFIED)

    def test_tampered_json_amount_and_csv_cell(self):
        folder = self.example()
        with open(os.path.join(folder, "shared-portfolio.json"), encoding="utf-8") as f:
            doc = json.load(f)
        doc["summary"][0]["net"] = str(float(doc["summary"][0]["net"]) + 1)
        with open(os.path.join(folder, "shared-portfolio.json"), "w", encoding="utf-8", newline="") as f:
            f.write(json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=True) + "\n")
        rewrite(os.path.join(folder, "summary.csv"), lambda d: d.replace(b"10000", b"10001", 1))
        result = pv.verify(folder, EXAMPLE_PANEL)
        self.assertEqual(result["code"], pv.DIFFERS)
        self.assertEqual(result["disagree"], ["shared-portfolio.json", "summary.csv"])
        self.assertRegex(dict((n, d) for n, _, d in result["files"])["summary.csv"], r"first difference at line 2, character \d+: saved '.*10001.*', replay '.*10000.*'")

    def test_line_endings_alone_are_reported_as_such(self):
        folder = self.example()
        rewrite(os.path.join(folder, "report.md"), lambda d: d.replace(b"\n", b"\r\n"))
        result = pv.verify(folder, EXAMPLE_PANEL)
        self.assertEqual((result["code"], result["disagree"]), (pv.DIFFERS, ["report.md"]))
        self.assertIn("only the line endings differ", result["files"][6][2])

    def test_wrong_missing_and_damaged_panels(self):
        folder = self.example()
        other = self.panel("other", *half_cent_tapes())
        result = pv.verify(folder, other)
        self.assertEqual((result["code"], result["status"]), (pv.WRONG_PANEL, "WRONG PANEL"))
        self.assertEqual(result["disagree"], [])                 # another panel says nothing about the saved files
        self.assertIn("not the one the run records", result["lines"][0])
        result = pv.verify(folder, os.path.join(self.tmp, "gone", "inputs.json"))
        self.assertEqual(result["code"], pv.CANNOT)
        self.assertIn("is not a file", result["lines"][0])
        # the right list, but one price file under it was changed: its own digest refuses it
        copy = os.path.join(self.tmp, "copy")
        shutil.copytree(EXAMPLE, copy)
        self.assertEqual(pv.verify(folder, os.path.join(copy, "inputs.json"))["code"], pv.VERIFIED)
        rewrite(os.path.join(copy, "tapes", "A.csv"), lambda d: d.replace(b"0", b"1", 1))
        result = pv.verify(folder, os.path.join(copy, "inputs.json"))
        self.assertEqual(result["code"], pv.CANNOT)
        self.assertIn("could not be replayed", result["lines"][0])
        # same stocks, one price changed and the list re-sealed: replays, but is not the recorded panel
        tapes, start, end = half_cent_tapes()
        first = pr.run(self.panel("first", tapes, start, end), self.out, name="first")
        tapes["A"][-1] = (tapes["A"][-1][0], "10.005", "10.125")
        result = pv.verify(first, self.panel("second", tapes, start, end))
        self.assertEqual(result["code"], pv.WRONG_PANEL)
        self.assertIn("the price file differs for A", result["lines"][0])
        self.assertEqual(pv.verify(os.path.join(self.tmp, "no-such-run"), EXAMPLE_PANEL)["code"], pv.CANNOT)
        self.assertEqual(pv.verify(self.out, EXAMPLE_PANEL)["code"], pv.CANNOT)      # the parent of runs is not a run
        self.assertEqual(pv.verify("", None)["code"], pv.CANNOT)

    def test_report_claims_a_replay_only_when_one_completed(self):
        folder, kept = self.example(), self.folder_run()
        claim, stopped = "Replayed all four strategies", "The replay did not complete, so no strategy was replayed"
        good = pv.verify(folder, EXAMPLE_PANEL)
        self.assertTrue(good["replayed"])
        self.assertIn(claim, "\n".join(pv.render(good)))
        copy = os.path.join(self.tmp, "copy")
        shutil.copytree(EXAMPLE, copy)
        cases = {}
        rewrite(os.path.join(copy, "tapes", "A.csv"), lambda d: d.replace(b"0", b"1", 1))
        cases["given panel, changed price file"] = (pv.verify(folder, os.path.join(copy, "inputs.json")), pv.CANNOT, "digest differs")
        with open(os.path.join(copy, "inputs.json"), "w") as f:
            f.write("{not json")
        cases["given panel, unreadable list"] = (pv.verify(folder, os.path.join(copy, "inputs.json")), pv.CANNOT, "cannot read the stock list")
        rewrite(os.path.join(kept, "panel", "tapes", "B.csv"), lambda d: d.replace(b"0", b"1", 1))
        cases["kept panel, changed price file"] = (pv.verify(kept), pv.DIFFERS, "panel/tapes/B.csv")
        for label, (result, code, words) in cases.items():
            with self.subTest(case=label):
                text = "\n".join(pv.render(result))
                self.assertEqual((result["code"], result["replayed"]), (code, False))
                self.assertIsNotNone(result["panel"])                # the panel was named, and still no replay is claimed
                self.assertNotIn(claim, text)
                self.assertIn(stopped, text)
                self.assertIn(words, text)
                self.assertIn("RESULT: " + result["status"], text)
        # no panel at all, and no run: neither line appears, because no replay was attempted
        for result in (pv.verify(folder), pv.verify(os.path.join(self.tmp, "none"), EXAMPLE_PANEL)):
            text = "\n".join(pv.render(result))
            self.assertFalse(result["replayed"])
            self.assertNotIn(claim, text)
            self.assertNotIn("Panel ", text)
        # a wrong panel did replay, and a damaged ledger did too
        wrong = pv.verify(folder, self.panel("other", *half_cent_tapes()))
        self.assertTrue(wrong["replayed"])
        self.assertIn(claim, "\n".join(pv.render(wrong)))
        # an engine stop while replaying is a failure message, not a claim
        with mock.patch.object(pr, "replay", side_effect=pr.RunProblem("the simulation stopped at that open")):
            result = pv.verify(folder, EXAMPLE_PANEL)
        self.assertEqual((result["code"], result["replayed"]), (pv.CANNOT, False))
        self.assertIn("the simulation stopped at that open", result["lines"][0])
        self.assertNotIn(claim, "\n".join(pv.render(result)))
        with mock.patch.object(pr, "replay", side_effect=ZeroDivisionError("odd")):
            result = pv.verify(folder, EXAMPLE_PANEL)
        self.assertEqual((result["code"], result["replayed"]), (pv.CANNOT, False))
        self.assertIn("ZeroDivisionError: odd", "\n".join(pv.render(result)))

    def test_a_one_unit_change_far_beyond_forty_decimals_is_shown_exactly(self):
        tiny = "0." + "0" * 219 + "7"                                # 220 decimal places
        rows = [(d, "5", "5") for d in DAYS[:11]] + [(DAYS[11], "5", "5"), (DAYS[12], "5", "5" + tiny[1:])]
        panel = self.panel("deep", {"Q": rows}, DAYS[11], DAYS[12])
        folder = pr.run(panel, self.out, name="deep")
        self.assertEqual(pv.verify(folder, panel)["code"], pv.VERIFIED)
        html, data = page_data(folder)
        self.assertEqual(data["local-run"]["unit"], "1" + "0" * 220)
        before = data["local-run"]["models"]["buy_hold"]["days"][-1]["equity"]
        edit_page(folder, lambda s: s["models"]["buy_hold"]["days"][-1].__setitem__("equity", str(int(before) + 1)))
        result = pv.verify(folder, panel)
        self.assertEqual(result["disagree"], [pr.DASHBOARD])
        line = result["dashboard"]["differences"][0]
        found = re.fullmatch(r"models\.buy_hold\.days\[1\]\.equity: saved (\S+), replay (\S+) \((.*)\)", line)
        self.assertTrue(found, line)
        saved, replay, gap = found.groups()
        self.assertNotEqual(saved, replay)                           # the two values are told apart on the page
        self.assertEqual(len(saved.partition(".")[2]), 220)
        from decimal import Decimal, localcontext
        with localcontext() as ctx:
            ctx.prec = 400
            self.assertEqual(Decimal(saved.replace("$", "")) - Decimal(replay.replace("$", "")), Decimal(1).scaleb(-220))
            self.assertEqual(Decimal(saved.replace("$", "")) * Decimal(10) ** 220, Decimal(int(before) + 1))
        self.assertEqual(gap, "saved is higher by exactly 1 unit of the 220th decimal place")
        self.assertIn(gap, "\n".join(pv.render(result)))            # and it reaches the report uncut
        # lower, by several units, in a page that stores a coarser unit than the replay
        self.assertEqual(pv._gap(pv.Fraction(5, 100), pv.Fraction(53, 1000), 1000), "saved is lower by exactly 3 units of the 3rd decimal place")
        self.assertEqual(pv._dollars(pv.Fraction(-1, 10 ** 50)), "-$0." + "0" * 49 + "1")
        self.assertEqual(pv._dollars(pv.Fraction(1234, 1)), "$1234.00")
        # the same last digit in a ledger: the report points at the character, not at the start of a long line
        clean = pr.run(panel, self.out, name="deep-csv")
        with open(os.path.join(clean, "days.csv"), "rb") as f:
            data = f.read()
        deep = re.search(rb"\.0{200,}\d+(?=[,\r\n])", data)                # an amount whose last digit is 200 places along
        last = deep.end() - 1
        number = data.count(b"\n", 0, last) + 1
        at = last - (data.rfind(b"\n", 0, last) + 1)
        with open(os.path.join(clean, "days.csv"), "wb") as f:
            f.write(data[:last] + (b"2" if data[last:last + 1] == b"1" else b"1") + data[last + 1:])
        detail = dict((n, d) for n, _, d in pv.verify(clean, panel)["files"])["days.csv"]
        self.assertIn("first difference at line %d, character %d:" % (number, at + 1), detail)
        shown = re.search(r"saved '(.*?)', replay '(.*?)'$", detail)
        self.assertNotEqual(shown.group(1), shown.group(2))              # the differing digit is inside what is shown
        self.assertEqual(len(shown.group(1)), len(shown.group(2)))
        self.assertLess(len(shown.group(1)), 100)

    def test_kept_panel_that_was_changed_is_named(self):
        folder = self.folder_run()
        tape = os.path.join(folder, "panel", "tapes", "A.csv")
        with open(tape, "rb") as f:
            original = f.read()
        rewrite(tape, lambda d: d.replace(b"0", b"1", 1))
        result = pv.verify(folder)
        self.assertEqual(result["code"], pv.DIFFERS)
        self.assertEqual(result["disagree"], ["panel/tapes/A.csv"])
        # changed and re-sealed in inputs.json: it replays, and the receipt kept beside it still names both files
        import hashlib
        with open(os.path.join(folder, "panel", "inputs.json"), encoding="utf-8") as f:
            listing = json.load(f)
        with open(tape, "rb") as f:
            listing["matches"][0]["sha256"] = hashlib.sha256(f.read()).hexdigest()
        with open(os.path.join(folder, "panel", "inputs.json"), "w", encoding="utf-8") as f:
            json.dump(listing, f)
        result = pv.verify(folder)
        self.assertEqual(result["code"], pv.DIFFERS)
        self.assertEqual(result["disagree"][:2], ["panel/inputs.json", "panel/tapes/A.csv"])
        with open(tape, "wb") as f:
            f.write(original)

    def test_portable_paths(self):
        folder = self.example()
        moved = os.path.join(self.tmp, "elsewhere", "renamed run (2)")
        shutil.copytree(folder, moved)
        panel_copy = os.path.join(self.tmp, "panel copy")
        shutil.copytree(EXAMPLE, panel_copy)
        self.assertEqual(pv.verify(moved, os.path.join(panel_copy, "inputs.json"))["code"], pv.VERIFIED)
        self.assertEqual(pv.verify(moved + os.sep, panel_copy)["code"], pv.VERIFIED)       # the panel's folder will do
        kept = self.folder_run()
        kept_moved = os.path.join(self.tmp, "elsewhere", "kept")
        shutil.copytree(kept, kept_moved)
        here = os.getcwd()
        try:
            os.chdir(os.path.join(self.tmp, "elsewhere"))
            result = pv.verify("kept")
            self.assertEqual((result["code"], result["run"]), (pv.VERIFIED, os.path.join(os.getcwd(), "kept")))
            self.assertEqual(pv.verify(os.path.join(".", "renamed run (2)"), os.path.relpath(panel_copy))["code"], pv.VERIFIED)
            self.assertEqual(pv.verify(os.path.join("kept", "..", "kept"))["code"], pv.VERIFIED)
        finally:
            os.chdir(here)
        with mock.patch.dict(os.environ, {"HOME": self.tmp, "USERPROFILE": self.tmp}):
            self.assertEqual(pv.verify(os.path.join("~", "elsewhere", "kept"))["code"], pv.VERIFIED)

    def test_subcent_and_long_decimal_prices_are_compared_exactly(self):
        tapes, start, end = half_cent_tapes()
        nine = {"Q": [(d, "600", "600") for d in DAYS[:11]] + [(DAYS[11], "600.0125", "600.113000001")]}
        huge = {"Z": [(d, "123456789012345678901234567890.5", "123456789012345678901234567890.5") for d in DAYS[:11]]
                + [(DAYS[11], "0.000000001", "0.000000003"), (DAYS[12], "0.000000002", "0.000000007")]}
        for name, (t, s, e) in {"half": (tapes, start, end), "nine": (nine, DAYS[11], DAYS[11]),
                                "huge": (huge, DAYS[11], DAYS[12])}.items():
            with self.subTest(panel=name):
                panel = self.panel(name, t, s, e)
                folder = pr.run(panel, self.out, name=name)
                result = pv.verify(folder, panel)
                self.assertEqual(result["code"], pv.VERIFIED, result["lines"])

                def smallest(study):                             # one unit of the page's smallest decimal place
                    day = study["models"]["buy_hold"]["days"][-1]
                    day["equity"] = str(int(day["equity"]) + 1)
                edit_page(folder, smallest)
                result = pv.verify(folder, panel)
                self.assertEqual((result["code"], result["disagree"]), (pv.DIFFERS, [pr.DASHBOARD]))
                self.assertIn("models.buy_hold.days", result["files"][-1][2])
                self.assertIn("The seven ledger and report files equal the replay", " ".join(result["lines"]))
        # the last decimal of a nine-decimal amount in a ledger
        panel = os.path.join(self.tmp, "nine", "inputs.json")
        folder = pr.run(panel, self.out, name="nine-b")
        rewrite(os.path.join(folder, "days.csv"), lambda d: d.replace(b"6001.130000010", b"6001.130000011", 1))
        result = pv.verify(folder, panel)
        self.assertEqual((result["code"], result["disagree"]), (pv.DIFFERS, ["days.csv"]))

    def test_the_same_figures_in_another_unit_are_equal(self):
        """A page that stores thousandths and one that stores ten-thousandths can hold the same exact dollars."""
        panel = self.panel("half", *half_cent_tapes())
        folder = pr.run(panel, self.out, name="half")

        def finer(study):
            def scale(node, key=None, inside=None):
                if isinstance(node, dict):
                    return {k: scale(v, k, key) for k, v in node.items()}
                if isinstance(node, list):
                    return [scale(v, key, inside) for v in node]
                if isinstance(node, str) and (key in pr._AMOUNTS or inside == "attribution"):
                    return str(int(node) * 10)
                return node
            study["models"] = scale(study["models"])
            study["unit"] = str(int(study["unit"]) * 10)
            study["fee"] = str(int(study["fee"]) * 10)
            study["config"]["start"] = str(int(study["config"]["start"]) * 10)
            study["config"]["fee"] = str(int(study["config"]["fee"]) * 10)
            study["warm"]["closes"] = {s: [None if c is None else str(int(c) * 10) for c in row]
                                       for s, row in study["warm"]["closes"].items()}
        edit_page(folder, finer)
        result = pv.verify(folder, panel)
        self.assertEqual(result["code"], pv.VERIFIED, result["files"][-1])

        def one_off(study):
            study["warm"]["closes"]["A"][0] = str(int(study["warm"]["closes"]["A"][0]) + 1)
        edit_page(folder, one_off)
        self.assertEqual(pv.verify(folder, panel)["disagree"], [pr.DASHBOARD])

    def test_cosmetic_page_differences_are_accepted(self):
        folder = self.example()
        page = os.path.join(folder, pr.DASHBOARD)

        def words(study):
            study["title"] = "My own title"
            study["local"] = "A source note written later."
        edit_page(folder, words)
        result = pv.verify(folder, EXAMPLE_PANEL)
        self.assertEqual(result["code"], pv.VERIFIED)
        self.assertIn("only its title or source note differ", result["dashboard"]["page"])
        rewrite(page, lambda d: re.sub(rb"<h1>.*?</h1>", b"<h1>Renamed</h1>", d, count=1))
        rewrite(page, lambda d: re.sub(rb"<title>.*?</title>", b"<title>Renamed</title>", d, count=1))
        self.assertIn("only its title", pv.verify(folder, EXAMPLE_PANEL)["dashboard"]["page"])
        rewrite(page, lambda d: d.replace(b"<style>", b"<style>body{margin:3px}", 1))          # style
        rewrite(page, lambda d: d.replace(b"</body>", b"<p>An extra paragraph.</p></body>", 1))  # layout
        rewrite(page, lambda d: d.replace(b"<script>", b"<script>/* older code */", 1))        # template code
        result = pv.verify(folder, EXAMPLE_PANEL)
        self.assertEqual((result["code"], states(result)[pr.DASHBOARD]), (pv.VERIFIED, "matches"))
        self.assertIn("was not checked", result["dashboard"]["page"])                  # said, not silently passed

    def test_changed_dashboard_figures_are_caught(self):
        panel = self.panel("half", *half_cent_tapes())
        clean = pr.run(panel, self.out, name="clean")

        def day(study, model="momentum1", index=0):
            return study["models"][model]["days"][index]
        changes = {
            "equity": lambda s: day(s).__setitem__("equity", str(int(day(s)["equity"]) + 100)),
            "cash": lambda s: day(s).__setitem__("cash", str(int(day(s)["cash"]) - 1)),
            "daily pnl": lambda s: day(s, "sma5", 1).__setitem__("pnl", "0"),
            "fill shares": lambda s: day(s, "buy_hold")["fills"][0].__setitem__("shares", 9),
            "fill price": lambda s: day(s, "buy_hold")["fills"][0].__setitem__("price", "10126"),
            "fill fee": lambda s: day(s, "buy_hold")["fills"][0].__setitem__("fee", "0"),
            "fill removed": lambda s: day(s, "buy_hold")["fills"].pop(),
            "fill session": lambda s: day(s, "buy_hold")["fills"][0].__setitem__("session", "close"),
            "position shares": lambda s: day(s, "buy_hold")["stocks"][0].__setitem__("shares", 11),
            "position value": lambda s: day(s, "buy_hold")["stocks"][1].__setitem__("value", "1"),
            "open price": lambda s: day(s, "buy_hold")["stocks"][0].__setitem__("open", "10126"),
            "close price": lambda s: day(s, "buy_hold")["stocks"][0].__setitem__("close", "10336"),
            "target": lambda s: day(s, "buy_hold")["stocks"][0].__setitem__("target", False),
            "buying cash": lambda s: day(s).__setitem__("buying_cash", "1"),
            "date": lambda s: day(s).__setitem__("date", "2001-01-16"),
            "day removed": lambda s: s["models"]["breakout10"]["days"].pop(),
            "total fees": lambda s: s["models"]["momentum1"].__setitem__("fees", "0"),
            "net": lambda s: s["models"]["momentum1"].__setitem__("net", "999999"),
            "gross": lambda s: s["models"]["sma5"].__setitem__("gross", "5"),
            "drawdown": lambda s: s["models"]["momentum1"].__setitem__("drawdown", 0.5),
            "episode": lambda s: s["models"]["momentum1"]["episode"].__setitem__("fall", "1"),
            "attribution": lambda s: s["models"]["buy_hold"]["attribution"].__setitem__("A", "0"),
            "strategy removed": lambda s: s["models"].pop("sma5"),
            "strategy added": lambda s: s["models"].__setitem__("extra", s["models"]["sma5"]),
            "config fee": lambda s: s["config"].__setitem__("fee", "0"),
            "config start": lambda s: s["config"].__setitem__("start", "20000000"),
            "config cap": lambda s: s["config"].__setitem__("cap", 100),
            "cap": lambda s: s.__setitem__("cap", 11),
            "fee": lambda s: s.__setitem__("fee", "2000"),
            "warm close": lambda s: s["warm"]["closes"]["B"].__setitem__(3, "1"),
            "warm date": lambda s: s["warm"]["dates"].__setitem__(0, "1999-01-01"),
            "exact flag": lambda s: s.__setitem__("exact", False),
            "unit": lambda s: s.__setitem__("unit", "100"),
            "bad unit": lambda s: s.__setitem__("unit", "999"),
            "float amount": lambda s: day(s).__setitem__("equity", 10002.6),
            "unknown figure": lambda s: s.__setitem__("bonus", "500"),
            "core part removed": lambda s: [d.pop("fills") for d in s["models"]["sma5"]["days"]],
        }
        for label, change in changes.items():
            with self.subTest(change=label):
                folder = os.path.join(self.out, "case-" + re.sub(r"\W", "-", label))
                shutil.copytree(clean, folder)
                edit_page(folder, change)
                result = pv.verify(folder, panel)
                self.assertEqual((result["code"], result["disagree"]), (pv.DIFFERS, [pr.DASHBOARD]), label)
                self.assertTrue(all(state == "matches" for name, state in states(result).items() if name != pr.DASHBOARD))
        for label, change in {
            "fee table": lambda d: d.replace(b'<script id="feeData" type="application/json">{}', b'<script id="feeData" type="application/json">{"x":1}'),
            "no data": lambda d: re.sub(rb'<script id="portfolioData".*?</script>', b"", d, flags=re.S),
            "two data blocks": lambda d: d.replace(b"</body>", b'<script id="portfolioData" type="application/json">{}</script></body>'),
            "unreadable data": lambda d: d.replace(b'<script id="portfolioData" type="application/json">{', b'<script id="portfolioData" type="application/json">{{'),
            "not text": lambda d: b"\xff\xfe" + d,
        }.items():
            with self.subTest(change=label):
                folder = os.path.join(self.out, "page-" + label.replace(" ", "-"))
                shutil.copytree(clean, folder)
                rewrite(os.path.join(folder, pr.DASHBOARD), change)
                result = pv.verify(folder, panel)
                self.assertEqual((result["code"], result["disagree"]), (pv.DIFFERS, [pr.DASHBOARD]), label)
        os.remove(os.path.join(clean, pr.DASHBOARD))
        result = pv.verify(clean, panel)
        self.assertEqual((result["code"], states(result)[pr.DASHBOARD]), (pv.DIFFERS, "missing"))

    def test_legacy_dashboards_are_limited_not_passed_and_not_rejected(self):
        panel = self.panel("half", *half_cent_tapes())
        folder = pr.run(panel, self.out, name="old")

        def older(study):                                        # the fields earlier versions did not write
            for key in ("config", "warm", "cap", "fee"):
                del study[key]
            for model in study["models"].values():
                for day in model["days"]:
                    for stock in day["stocks"]:
                        del stock["open"]
        edit_page(folder, older)
        result = pv.verify(folder, panel)
        self.assertEqual((result["code"], result["status"]), (pv.LIMITED, "VERIFIED, DASHBOARD LIMITED"))
        self.assertEqual(result["disagree"], [])
        self.assertEqual(states(result)[pr.DASHBOARD], "limited")
        said = " ".join(result["lines"])
        for word in ("(config)", "(warm)", "(open)", "were not checked", "seven ledger and report files equal"):
            self.assertIn(word, said)
        self.assertNotIn("embedded accounting data equals it exactly", said)       # no claim that all current data was checked
        self.assertGreater(result["dashboard"]["checked"], 0)
        # what an old page does hold is still compared exactly
        edit_page(folder, lambda s: s["models"]["buy_hold"]["days"][0].__setitem__("equity", "1"))
        result = pv.verify(folder, panel)
        self.assertEqual((result["code"], result["disagree"]), (pv.DIFFERS, [pr.DASHBOARD]))
        # a page with no exact unit: nothing in it can be read exactly, and the result says so
        other = pr.run(panel, self.out, name="older")
        edit_page(other, lambda s: s.pop("unit"))
        result = pv.verify(other, panel)
        self.assertEqual(result["code"], pv.LIMITED)
        self.assertIn("nothing in this dashboard was checked", " ".join(result["lines"]))
        # and intact ledgers stay verified beside a limited page while a damaged ledger still fails
        rewrite(os.path.join(other, "fills.csv"), lambda d: d[:-2] + b"9\n")
        self.assertEqual(pv.verify(other, panel)["disagree"], ["fills.csv"])


class Command(Base):
    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pr.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_exit_status_and_report(self):
        folder, kept = self.example(), self.folder_run()
        code, out, err = self.call("--verify", kept)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("RESULT: VERIFIED", out)
        self.assertIn("kept in the run folder", out)
        code, out, err = self.call("--verify", folder)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--panel", err)
        code, out, err = self.call("--verify", folder, "--panel", EXAMPLE_PANEL)
        self.assertEqual(code, 0)
        self.assertEqual(len(re.findall(r"^  MATCHES ", out, re.M)), 8)
        rewrite(os.path.join(folder, "positions.csv"), lambda d: d.replace(b"long", b"cash", 1))
        code, out, err = self.call("--verify", folder, "--panel", EXAMPLE_PANEL)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"(?m)^  DIFFERS +positions\.csv +first difference at line 2, character \d+: saved '.*cash.*', replay '.*long.*'")
        self.assertIn("RESULT: DIFFERS", out)
        self.assertIn("1 file disagrees with the replay: positions.csv.", out)
        code, out, err = self.call("--verify", kept, "--panel", EXAMPLE_PANEL)       # an explicit panel wins over the kept one
        self.assertIn("(given)", out)
        code, out, err = self.call("--verify", folder, "--panel", self.panel("other", *half_cent_tapes()))
        self.assertEqual(code, 4)
        self.assertIn("RESULT: WRONG PANEL", out)
        edit = lambda s: [s.pop(k) for k in ("config", "warm", "cap", "fee")]  # noqa: E731
        edit_page(kept, edit)
        code, out, err = self.call("--verify", kept)
        self.assertEqual(code, 3)
        self.assertIn("RESULT: VERIFIED, DASHBOARD LIMITED", out)
        self.assertRegex(out, r"(?m)^  LIMITED +dashboard\.html")

    def test_verify_stands_alone(self):
        folder = self.example()
        for extra in (["--out", self.out], ["--example"], ["--list", self.out], ["--name", "x"], ["--open"],
                      ["--prices", self.tmp], ["--start", "2001-01-17"], ["--synthetic"]):
            code, out, err = self.call("--verify", folder, "--panel", EXAMPLE_PANEL, *extra)
            self.assertEqual((code, out), (2, ""), extra)
            self.assertIn("--verify RUN_FOLDER takes only --panel", err)
        self.assertEqual(self.call("--verify", "")[0], 2)

    def test_list_and_normal_runs_are_unchanged(self):
        folder = self.example()
        kept = self.folder_run()
        before = tree(self.out)
        code, out, err = self.call("--list", self.out)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines(), saved_runs.listing(saved_runs.scan(self.out)))
        self.assertEqual(self.call("--list", self.out, "--panel", EXAMPLE_PANEL)[0], 2)      # --list is still used on its own
        self.assertEqual(self.call("--verify", folder, "--panel", EXAMPLE_PANEL)[0], 0)
        self.assertEqual(self.call("--verify", kept)[0], 0)
        self.assertEqual(tree(self.out), before)
        # a new run is what prepare() gives, and prepare() is the replay plus the page
        files = pr.prepare(EXAMPLE_PANEL, label="again")
        engine, study, heading = pr.replay(EXAMPLE_PANEL, "again")
        self.assertEqual({n: files[n] for n in pr.ENGINE_FILES}, engine)
        self.assertEqual(files[pr.DASHBOARD], pr.page_html(study, heading=heading))
        self.assertEqual(heading, "Local shared run")
        self.assertEqual(pr.replay(EXAMPLE_PANEL, historical_note="Example month.")[2], "Historical shared portfolio")
        code, out, err = self.call("--example", "--out", self.out, "--name", "again")
        self.assertEqual(code, 0)
        again = os.path.join(self.out, "again")
        for name in pr.ENGINE_FILES + (pr.DASHBOARD,):
            with open(os.path.join(again, name), encoding="utf-8", newline="") as f:
                self.assertEqual(f.read(), files[name], name)
        for name in pr.ENGINE_FILES:                             # and equal to the first run of the same panel
            with open(os.path.join(again, name), "rb") as a, open(os.path.join(folder, name), "rb") as b:
                self.assertEqual(a.read(), b.read(), name)


class Background(unittest.TestCase):
    def test_replay_runs_off_the_calling_thread_one_at_a_time(self):
        gate, seen, results = threading.Event(), [], []
        done = threading.Event()

        def work(folder, panel):
            seen.append((threading.get_ident(), folder, panel))
            gate.wait(5)
            return {"code": 0, "run": folder}
        verifier = pv.Verifier(work)
        finish = lambda result: (results.append(result), done.set())  # noqa: E731
        self.assertTrue(verifier.start("run", "panel", finish))
        self.assertTrue(verifier.busy)
        self.assertFalse(verifier.start("run", "panel", finish))         # a second press is ignored
        self.assertEqual(results, [])                                    # start returned before the work ended
        gate.set()
        self.assertTrue(done.wait(5))
        self.assertEqual(results, [{"code": 0, "run": "run"}])
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0][0], threading.get_ident())
        self.assertFalse(verifier.busy)

    def test_unexpected_error_becomes_a_status(self):
        done, results = threading.Event(), []

        def work(folder, panel):
            raise RuntimeError("boom")
        self.assertTrue(pv.Verifier(work).start("run", None, lambda r: (results.append(r), done.set())))
        self.assertTrue(done.wait(5))
        self.assertEqual(results[0]["code"], pv.CANNOT)
        self.assertIn("RuntimeError: boom", results[0]["lines"][0])


if __name__ == "__main__":
    unittest.main()

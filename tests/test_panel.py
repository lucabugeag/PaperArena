"""Panel execution from synthetic tapes, including failures during staging."""
import hashlib
import json
import os
import tempfile
import unittest
from unittest import mock

from paperarena import __version__, panel
from paperarena.arena import report_json, run_file
from tests.commands import invoke

START = "2031-02-01"

MAIN = ([50, 51, 52, 53, 54, 55, 54, 53, 52, 51, 52], [(52, 53), (54, 56), (57, 56), (55, 54), (53, 50), (49, 51)])
FLAT = ([20] * 11, [(20, 20), (20, 20), (25, 25)])
FLIP = ([20] * 10 + [21], [(21, 19), (19, 17), (17, 18), (18, 20)])
# AHEAD: buy_and_hold 10 @ 30 -> 10 @ 24 = -60 - 2 fees = -62. momentum1 buys 10 @ 30 (the last warm-up close
# rose 20 -> 21); the first close 28 is above 21 so it holds; the second close 27 is down, so it sells 10 @ the
# third open 27 = -30 - 2 fees = -32; later closes only fall. momentum1 is +30.00 ahead and still lost 32.00.
AHEAD = ([20] * 10 + [21], [(30, 28), (29, 27), (27, 26), (26, 24)])


def tape_text(warm, evals):
    lines = ["Date,Open,Close"]
    lines += ["2031-01-%02d,1.00,%s.00" % (i + 1, c) for i, c in enumerate(warm)]
    lines += ["2031-02-%02d,%s.00,%s.00" % (i + 1, o, c) for i, (o, c) in enumerate(evals)]
    return "\n".join(lines) + "\n"


def digests(folder):
    out = {}
    for base, _, names in os.walk(folder):
        for n in names:
            with open(os.path.join(base, n), "rb") as f:
                out[os.path.relpath(os.path.join(base, n), folder)] = hashlib.sha256(f.read()).hexdigest()
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="panel test ")          # a path with spaces
        self.addCleanup(self._dir.cleanup)
        self.tmp = self._dir.name
        self.assertIn(" ", self.tmp)
        self.src = os.path.join(self.tmp, "my panel")
        self.out = os.path.join(self.tmp, "new runs", "first run")
        self.elsewhere = os.path.join(self.tmp, "some other folder")
        os.mkdir(self.elsewhere)

    def make(self, matches=None):
        """Write a panel list and tapes only (no results)."""
        matches = matches or {"A": MAIN, "B": FLAT, "C": FLIP}
        os.makedirs(os.path.join(self.src, "tapes"))
        listed = []
        for mid, (warm, evals) in matches.items():
            data = tape_text(warm, evals).encode("utf-8")
            with open(os.path.join(self.src, "tapes", mid + ".csv"), "wb") as f:
                f.write(data)
            listed.append({"id": mid, "symbol": "SYM" + mid, "holdout_start": START, "csv": "tapes/%s.csv" % mid,
                           "end": "2031-02-%02d" % len(evals), "rows": len(warm) + len(evals),
                           "sha256": hashlib.sha256(data).hexdigest()})
        self.write_list({"matches": listed})
        return listed

    def write_list(self, spec):
        with open(os.path.join(self.src, "inputs.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(spec, f, indent=2)

    def change(self, fn):
        with open(os.path.join(self.src, "inputs.json"), encoding="utf-8") as f:
            spec = json.load(f)
        fn(spec["matches"])
        self.write_list(spec)

    def command(self, *args, cwd=None):
        return invoke(panel.main, args, cwd or self.elsewhere)

    def run_it(self, out=None, cwd=None):
        return self.command(os.path.join(self.src, "inputs.json"), "--out", out or self.out, cwd=cwd)

    def no_leftovers(self):
        """No staging folder anywhere under the test folder."""
        for base, dirs, _ in os.walk(self.tmp):
            self.assertFalse([d for d in dirs if d.startswith(".paperarena-staging-")], base)

    def refused(self, needle, out=None):
        before = digests(self.src)
        code, stdout, stderr = self.run_it(out)
        self.assertEqual(code, 1, stderr)                     # exit status 1
        self.assertEqual(stdout, "")
        self.assertIn(needle, stderr)
        self.assertIn("No result was produced. Exit status 1.", stderr)
        self.assertEqual(digests(self.src), before)           # the source survives
        self.no_leftovers()
        if out is None:
            self.assertFalse(os.path.exists(self.out))        # nothing that could look complete
            self.assertFalse(os.path.exists(os.path.dirname(self.out)))
        return stderr


class Success(Base):
    def test_one_command_writes_the_complete_set(self):
        self.make()
        before = digests(self.src)
        code, stdout, stderr = self.run_it()
        self.assertEqual((code, stderr), (0, ""))             # exit status 0
        self.assertEqual(digests(self.src), before)
        self.assertEqual(sorted(digests(self.out)), sorted(
            ["attribution.json", "overview.html", "run.json"] + [os.path.join("results", m + ".json") for m in "ABC"]))
        self.no_leftovers()
        self.assertIn("3 matches run, audited and replayed", stdout)
        self.assertIn("not a portfolio return", stdout)
        # each report is byte for byte what the frozen arena command writes for that tape, ticker and start date
        for mid in "ABC":
            want = report_json(run_file(os.path.join(self.src, "tapes", mid + ".csv"), START, symbol="SYM" + mid,
                                        engine_version=__version__)).encode("utf-8")
            with open(os.path.join(self.out, "results", mid + ".json"), "rb") as f:
                got = f.read()
            self.assertEqual(got, want, mid)
            rep = json.loads(got.decode("utf-8"))
            self.assertEqual((rep["manifest"]["input"]["file_name"], rep["manifest"]["parameters"]["symbol_label"],
                              rep["manifest"]["parameters"]["holdout_start"]), (mid + ".csv", "SYM" + mid, START))
            self.assertEqual((rep["manifest"]["parameters"]["initial_cash"],
                              rep["manifest"]["parameters"]["share_cap_per_trade"],
                              rep["manifest"]["parameters"]["fee_per_filled_order"]), ("10000", 10, "1"))
        with open(os.path.join(self.out, "attribution.json"), encoding="utf-8") as f:
            att = json.load(f)
        self.assertEqual((att["complete"], att["problems"], att["replayed_from_tapes"],
                          att["checked_against_panel_list"], att["panel"]["matches"]),
                         (True, [], True, "inputs.json", 3))
        self.assertTrue(all(i["replayed"] for i in att["inputs"]))
        # Hand-calculated values: A +40, B -48, C +8 for momentum1
        self.assertEqual(att["panel"]["per_candidate"]["momentum1"]["sum_net_difference"], "0.00")
        with open(os.path.join(self.out, "run.json"), encoding="utf-8") as f:
            rec = json.load(f)
        self.assertEqual((rec["schema"], rec["status"], rec["panel"], len(rec["matches"])),
                         ("paperarena.panel.run/1", "complete", "my panel", 3))
        got = digests(self.out)
        for rel, meta in rec["files"].items():
            self.assertEqual(got[os.path.join(*rel.split("/"))], meta["sha256"], rel)
        self.assertEqual(len(rec["files"]), len(got) - 1)     # everything except run.json itself
        self.assertEqual(rec["panel_list"]["sha256"], before["inputs.json"])

    def test_result_does_not_depend_on_the_working_directory_or_destination(self):
        self.make()
        other = os.path.join(self.tmp, "second place", "run two")
        self.assertEqual(self.run_it()[0], 0)
        self.assertEqual(self.run_it(out=other, cwd=self.src)[0], 0)
        self.assertEqual(digests(other), digests(self.out))
        # a relative panel list and destination, from the panel's parent folder
        code, _, err = self.command(os.path.join("my panel", "inputs.json"), "--out", "third run", cwd=self.tmp)
        self.assertEqual(code, 0, err)
        self.assertEqual(digests(os.path.join(self.tmp, "third run")), digests(self.out))
        for n in ("attribution.json", "overview.html", "run.json"):
            with open(os.path.join(self.out, n), "rb") as f:
                data = f.read()
            self.assertNotIn(self.tmp.encode(), data)         # no absolute paths
            self.assertNotIn(b"\r", data)

    def test_overview_is_stand_alone_and_labelled(self):
        self.make({"A": MAIN, "D": AHEAD})
        self.assertEqual(self.run_it()[0], 0)
        with open(os.path.join(self.out, "overview.html"), encoding="utf-8") as f:
            page = f.read()
        for needle in ("<title>PaperArena panel overview: my panel</title>", "Rules arena-1, engine %s" % __version__,
                       "buy_and_hold: buys at the first open and holds to the last close",
                       "its own $10,000.00 paper account", "At most 10 shares per trade", "$1.00 per filled order",
                       "sums over 2 separate $10,000.00 accounts", "They are not the return of one portfolio.",
                       "It can still have lost money.", "Candidates against buy_and_hold, across the 2 matches",
                       "<th>Wins</th><th>Ties</th><th>Losses</th>"):
            self.assertIn(needle, page)
        for banned in ("http://", "https://", "<script", "<link", "<img", "@import", "url("):
            self.assertNotIn(banned, page)                    # nothing is loaded from anywhere
        # D: momentum1 ends 30.00 ahead of the benchmark and still lost 32.00 (worked above)
        with open(os.path.join(self.out, "attribution.json"), encoding="utf-8") as f:
            d = [m for m in json.load(f)["matches"] if m["id"] == "D"][0]
        self.assertEqual((d["entrants"]["buy_and_hold"]["net_pnl"], d["entrants"]["momentum1"]["net_pnl"],
                          d["paired"]["momentum1"]["net_difference"], d["paired"]["momentum1"]["outcome"]),
                         ("-62.00", "-32.00", "30.00", "above"))
        self.assertIn('<td class="edge neg">&minus;$32.00</td><td class="pos">+$30.00 <span class="tag"', page)
        self.assertIn("&dagger; marks a candidate that finished ahead of the benchmark but still lost money.", page)

    def test_wording_is_neutral_about_where_the_prices_came_from(self):
        self.make()
        self.assertEqual(self.run_it()[0], 0)
        with open(os.path.join(self.out, "overview.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn("3 matches of simulated paper trading on the price tapes named in the panel list.", page)
        self.assertIn("does not know where they came from", page)
        self.assertNotIn("historical", page)
        self.assertNotIn("Synthetic example", page)          # only when the panel list says so
        with open(os.path.join(self.out, "run.json"), encoding="utf-8") as f:
            self.assertIs(json.load(f)["panel_list"]["declared_synthetic"], False)

    def test_synthetic_and_description_fields_are_typed(self):
        self.make()
        with open(os.path.join(self.src, "inputs.json"), encoding="utf-8") as f:
            spec = json.load(f)
        self.write_list(dict(spec, synthetic="yes"))
        self.refused("'synthetic' must be true or false")
        self.write_list(dict(spec, description=["a"]))
        self.refused("'description' must be text")
        self.write_list(dict(spec, synthetic=True, description="made up <b>by me</b>"))
        self.assertEqual(self.run_it()[0], 0)
        with open(os.path.join(self.out, "overview.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn("Synthetic example", page)
        self.assertIn("made up &lt;b&gt;by me&lt;/b&gt;", page)

    def test_an_existing_destination_keeps_its_files_and_gains_the_results(self):
        self.make()
        os.makedirs(self.out)
        with open(os.path.join(self.out, "my notes.txt"), "w") as f:
            f.write("mine")
        code, _, err = self.run_it()
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(os.listdir(self.out)), ["attribution.json", "my notes.txt", "overview.html",
                                                        "results", "run.json"])
        with open(os.path.join(self.out, "my notes.txt")) as f:
            self.assertEqual(f.read(), "mine")
        self.no_leftovers()


class Refusals(Base):
    def test_missing_tape(self):
        self.make()
        os.rename(os.path.join(self.src, "tapes", "B.csv"), os.path.join(self.tmp, "B.csv"))
        err = self.refused("B (entry 2): tape tapes/B.csv not found")
        self.assertNotIn("Traceback", err)

    def test_wrong_hash(self):
        self.make()
        self.change(lambda m: m[1].update(sha256="0" * 64))
        self.refused("B: wrong hash: tape tapes/B.csv has sha256")

    def test_a_tape_edited_after_the_list_was_written(self):
        self.make()
        with open(os.path.join(self.src, "tapes", "C.csv"), "ab") as f:
            f.write(b"2031-02-05,20.00,21.00\n")
        self.refused("C: wrong hash")

    def test_duplicate_match_by_id(self):
        self.make()
        self.change(lambda m: m.append(dict(m[0])))
        self.refused("A (entry 4): duplicate match: id already used by entry 1")
        self.change(lambda m: m[3].update(id="a"))            # the same file name on Windows
        self.refused("a (entry 4): duplicate match: id already used by entry 1")

    def test_duplicate_match_under_another_id(self):
        self.make()
        self.change(lambda m: m.append(dict(m[0], id="A-again")))
        self.refused("A-again (entry 4): duplicate match: same tape (sha256) and holdout start as A")

    def test_misdeclared_final_session(self):
        self.make()
        self.change(lambda m: m[0].update(end="2031-02-05"))
        self.refused("A: the tape's final session is 2031-02-06, the panel list declares end 2031-02-05")

    def test_misdeclared_row_count(self):
        self.make()
        self.change(lambda m: m[2].update(rows=16))
        self.refused("C: 15 warm-up plus evaluation sessions, the panel list declares rows 16")

    def test_first_evaluation_date_not_on_the_tape_or_without_warm_up(self):
        self.make()
        self.change(lambda m: m[0].update(holdout_start="2031-03-01"))
        self.refused("A: ")
        self.change(lambda m: m[0].update(holdout_start="2031-01-05"))
        self.refused("A: ")

    def test_incomplete_entries_are_all_reported_before_anything_runs(self):
        self.make()

        def spoil(m):
            del m[0]["symbol"]
            m[1]["sha256"] = None
            del m[2]["csv"]
        self.change(spoil)
        err = self.refused("the panel list inputs.json was refused:")
        for needle in ("A (entry 1): required field 'symbol' is missing",
                       "B (entry 2): required field 'sha256' must be non-empty text",
                       "C (entry 3): required field 'csv' is missing"):
            self.assertIn(needle, err)

    def test_unsafe_ids_and_tape_paths(self):
        self.make()
        self.change(lambda m: m[0].update(id="../A"))
        self.refused("'id' becomes a file name")
        self.change(lambda m: m[0].update(id="A", csv="../my panel/tapes/A.csv"))
        self.refused("'csv' must be a plain relative path")
        self.change(lambda m: m[0].update(csv=os.path.join(self.src, "tapes", "A.csv")))
        self.refused("'csv' must be a plain relative path")

    def test_a_tape_that_is_not_a_valid_price_file(self):
        self.make()
        bad = b"Date,Open,Close\n2031-01-01,1.00,abc\n"
        with open(os.path.join(self.src, "tapes", "B.csv"), "wb") as f:
            f.write(bad)
        self.change(lambda m: m[1].update(sha256=hashlib.sha256(bad).hexdigest()))
        self.refused("B: ")

    def test_lists_that_are_not_panel_lists(self):
        os.makedirs(self.src)
        self.refused("inputs.json not found")
        for text, needle in (("{not json", "is not readable JSON"), ("[]", "non-empty 'matches' list"),
                             ('{"matches": []}', "non-empty 'matches' list")):
            with open(os.path.join(self.src, "inputs.json"), "w") as f:
                f.write(text)
            self.refused(needle)

    def test_usage_errors_exit_2(self):
        self.make()
        code, out, err = self.command(os.path.join(self.src, "inputs.json"))          # no --out
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--out", err)
        code, out, err = self.command(os.path.join(self.src, "inputs.json"), "--out", self.out, "--fee", "0")
        self.assertEqual((code, out), (2, ""))                # there is no way to change the frozen defaults
        self.assertFalse(os.path.exists(self.out))


class Destination(Base):
    def user_folder(self):
        os.makedirs(self.out)
        with open(os.path.join(self.out, "my notes.txt"), "w") as f:
            f.write("mine")
        os.mkdir(os.path.join(self.out, "old work"))
        with open(os.path.join(self.out, "old work", "report.json"), "w") as f:
            f.write("{}")
        return digests(self.out)

    def test_a_failed_run_leaves_an_existing_destination_exactly_as_it_was(self):
        self.make()
        self.change(lambda m: m[1].update(sha256="0" * 64))
        before = self.user_folder()
        self.refused("wrong hash", out=self.out)
        self.assertEqual(digests(self.out), before)
        self.assertEqual(sorted(os.listdir(self.out)), ["my notes.txt", "old work"])   # no run.json, no results

    def test_earlier_results_are_never_replaced(self):
        self.make()
        self.assertEqual(self.run_it()[0], 0)
        before = digests(self.out)
        self.refused("already holds results, attribution.json, overview.html, run.json", out=self.out)
        self.assertEqual(digests(self.out), before)
        for name in ("results", "RUN.JSON"):                  # one reserved name is enough, in any letter case
            alone = os.path.join(self.tmp, "holds " + name)
            os.makedirs(os.path.join(alone, name))
            self.refused("already holds", out=alone)
            self.assertEqual(os.listdir(alone), [name])

    def test_destination_cannot_be_the_supplied_folders_or_a_file(self):
        self.make()
        self.refused("is the panel list's own folder", out=self.src)
        self.refused("is the tapes folder or inside it", out=os.path.join(self.src, "tapes"))
        self.refused("is the tapes folder or inside it", out=os.path.join(self.src, "tapes", "run"))
        a_file = os.path.join(self.tmp, "a file.txt")
        with open(a_file, "w") as f:
            f.write("x")
        self.refused("exists and is not a folder", out=a_file)
        with open(a_file) as f:
            self.assertEqual(f.read(), "x")

    def test_archived_reports_beside_the_list_are_ignored_and_preserved(self):
        self.make()
        os.mkdir(os.path.join(self.src, "results"))
        with open(os.path.join(self.src, "results", "A.json"), "w") as f:
            f.write("an old report that is not even valid")
        with open(os.path.join(self.src, "attribution.json"), "w") as f:
            f.write("old")
        before = digests(self.src)
        code, _, err = self.run_it()
        self.assertEqual(code, 0, err)
        self.assertEqual(digests(self.src), before)

    def test_a_move_that_fails_half_way_is_taken_back(self):
        self.make()
        before = self.user_folder()
        real = os.rename

        def failing(a, b):
            if os.path.basename(b) == "overview.html":
                raise OSError("disk says no")
            return real(a, b)
        with mock.patch("os.rename", failing):
            code, out, err = self.command(os.path.join(self.src, "inputs.json"), "--out", self.out)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("could not move the finished results", err)
        self.assertEqual(digests(self.out), before)
        self.assertEqual(sorted(os.listdir(self.out)), ["my notes.txt", "old work"])
        self.no_leftovers()

    def test_a_failed_first_move_creates_no_destination(self):
        self.make()
        with mock.patch("os.rename", side_effect=OSError("disk says no")):
            code, out, err = self.command(os.path.join(self.src, "inputs.json"), "--out", self.out)
        self.assertEqual((code, out), (1, ""))
        self.assertFalse(os.path.exists(self.out))
        self.assertFalse(os.path.exists(os.path.dirname(self.out)))
        self.no_leftovers()


if __name__ == "__main__":
    unittest.main()

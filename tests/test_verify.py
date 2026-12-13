"""Read-only verification of synthetic runs, including deliberately damaged copies."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest

from paperarena import panel, verify
from tests.commands import invoke

START = "2031-02-01"

MAIN = ([50, 51, 52, 53, 54, 55, 54, 53, 52, 51, 52], [(52, 53), (54, 56), (57, 56), (55, 54), (53, 50), (49, 51)])
FLAT = ([20] * 11, [(20, 20), (20, 20), (25, 25)])
FLIP = ([20] * 10 + [21], [(21, 19), (19, 17), (17, 18), (18, 20)])


def tape_text(warm, evals):
    lines = ["Date,Open,Close"]
    lines += ["2031-01-%02d,1.00,%s.00" % (i + 1, c) for i, c in enumerate(warm)]
    lines += ["2031-02-%02d,%s.00,%s.00" % (i + 1, o, c) for i, (o, c) in enumerate(evals)]
    return "\n".join(lines) + "\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(folder):
    """Every folder and file under `folder`: names, bytes and modification times."""
    out = {}
    for base, dirs, names in os.walk(folder):
        for d in dirs:
            out[os.path.relpath(os.path.join(base, d), folder) + os.sep] = "dir"
        for n in names:
            p = os.path.join(base, n)
            with open(p, "rb") as f:
                out[os.path.relpath(p, folder)] = (sha(f.read()), os.stat(p).st_mtime_ns)
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="verify test ")         # a path with spaces
        self.addCleanup(self._dir.cleanup)
        self.tmp = self._dir.name
        self.assertIn(" ", self.tmp)
        self.src = os.path.join(self.tmp, "my panel")
        self.run_dir = os.path.join(self.tmp, "saved runs", "first run")
        self.elsewhere = os.path.join(self.tmp, "some other folder")
        os.mkdir(self.elsewhere)
        self.list_path = os.path.join(self.src, "inputs.json")

    def make(self, name=None):
        """A panel list, three made-up tapes, and a finished run made by the real runner."""
        os.makedirs(os.path.join(self.src, "tapes"))
        listed = []
        for mid, (warm, evals) in {"A": MAIN, "B": FLAT, "C": FLIP}.items():
            data = tape_text(warm, evals).encode("utf-8")
            with open(os.path.join(self.src, "tapes", mid + ".csv"), "wb") as f:
                f.write(data)
            listed.append({"id": mid, "symbol": "SYM" + mid, "holdout_start": START, "csv": "tapes/%s.csv" % mid,
                           "sha256": sha(data)})
        with open(self.list_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"matches": listed}, f, indent=2)
        args = [self.list_path, "--out", self.run_dir] + (["--name", name] if name else [])
        code, _, err = invoke(panel.main, args, self.elsewhere)
        self.assertEqual(code, 0, err)

    # --- ways to damage a copy -------------------------------------------------------------------------------
    def read(self, *rel):
        with open(os.path.join(self.run_dir, *rel), "rb") as f:
            return f.read()

    def write(self, data, *rel):
        with open(os.path.join(self.run_dir, *rel), "wb") as f:
            f.write(data)

    def edit(self, old, new, *rel):
        data = self.read(*rel)
        self.assertIn(old, data)
        self.write(data.replace(old, new, 1), *rel)

    def receipt(self, fn):
        rec = json.loads(self.read("run.json").decode("utf-8"))
        fn(rec)
        self.write((json.dumps(rec, indent=2, sort_keys=True) + "\n").encode("utf-8"), "run.json")

    def refresh_receipt(self, rel):
        """Make the receipt agree with the saved bytes of one file (what a careful forger would do)."""
        data = self.read(*rel.split("/"))
        self.receipt(lambda rec: rec["files"].__setitem__(rel, {"bytes": len(data), "sha256": sha(data)}))

    # --- the real command ------------------------------------------------------------------------------------
    def check(self, expected, *needles, list_path=None, run_dir=None, extra=()):
        list_path, run_dir = list_path or self.list_path, run_dir or self.run_dir
        before = snapshot(self.tmp)
        code, out, err = invoke(verify.main, [list_path, run_dir, *extra], self.elsewhere)
        self.assertEqual(code, expected, out + err)
        self.assertEqual(snapshot(self.tmp), before)          # nothing created, changed, touched or deleted
        if not extra:
            self.assertIn("Exit status %d." % expected, out)
            self.assertIn("A deterministic replay cannot prove:", out)
        for n in needles:
            self.assertIn(n, out)
        return out

    def line(self, out, start):
        return [l for l in out.splitlines() if l.startswith(start)][0]


class Matching(Base):
    def test_fully_matching_run(self):
        self.make()
        out = self.check(0, "Verdict: VERIFIED", "Financial results reproduced: yes",
                         "Saved files match their receipt: yes", "Displayed report matched: yes",
                         "3 match reports and the fee attribution equal the replay byte for byte")
        for n in range(1, 6):
            self.assertTrue(self.line(out, "%d. " % n).endswith(": ok"), out)
        self.assertNotIn("PROBLEM", out)

    def test_custom_panel_name(self):
        self.make(name="Team's first try")
        self.assertIn(b"first try", self.read("overview.html"))
        self.check(0, "Verdict: VERIFIED", "Team's first try")

    def test_moved_and_renamed_folders(self):
        self.make(name="a label")
        new_src = os.path.join(self.tmp, "moved here", "panel renamed")
        new_run = os.path.join(self.tmp, "archive 2032", "run renamed")
        os.makedirs(os.path.dirname(new_src)), os.makedirs(os.path.dirname(new_run))
        shutil.move(self.src, new_src), shutil.move(self.run_dir, new_run)
        self.check(0, "Verdict: VERIFIED", list_path=os.path.join(new_src, "inputs.json"), run_dir=new_run)

    def test_relative_paths(self):
        self.make()
        before = snapshot(self.tmp)
        args = [os.path.join("my panel", "inputs.json"), os.path.join("saved runs", "first run")]
        code, out, err = invoke(verify.main, args, self.tmp)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(snapshot(self.tmp), before)

    def test_json_output(self):
        self.make()
        doc = json.loads(self.check(0, extra=["--json"]))
        self.assertEqual(doc["exit_status"], 0)
        self.assertEqual(doc["schema"], "paperarena.verify.report/1")
        self.assertEqual([doc["steps"][s]["status"] for s in verify.STEPS], ["ok"] * 5)
        self.assertEqual(len(doc["cannot_prove"]), 4)
        self.edit(b"<h1>", b"<h1>Old: ", "overview.html")
        self.refresh_receipt("overview.html")
        doc = json.loads(self.check(3, extra=["--json"]))
        self.assertEqual((doc["exit_status"], doc["steps"]["money"]["status"], doc["steps"]["presentation"]["status"]),
                         (3, "ok", "PROBLEM"))

    def test_notes_are_allowed(self):
        """Text notes inside results/, and anything outside results/, do not belong to the run and do not fail it."""
        self.make()
        self.write(b"checked on Tuesday\n", "results", "my notes.txt")
        self.write(b"# reading order\n", "results", "README.md")
        os.mkdir(os.path.join(self.run_dir, "results", "scratch"))
        self.write(b"{}", "results", "scratch", "inside a subfolder.json")
        self.write(b"hello\n", "notes about this run.txt")
        self.write(b'{"mine": true}\n', "my own analysis.json")           # outside results/
        os.mkdir(os.path.join(self.run_dir, "charts"))
        self.write(b"x", "charts", "picture.png")
        out = self.check(0, "Verdict: VERIFIED", "Unlisted match files in results: none",
                         "note: results/ also holds 3 other items that are not .json match files and not part of "
                         "this run (README.md, my notes.txt, scratch)")
        self.assertNotIn("PROBLEM", out)


class Receipt(Base):
    def test_absent_receipt_is_incomplete(self):
        self.make()
        os.remove(os.path.join(self.run_dir, "run.json"))
        out = self.check(7, "Verdict: INCOMPLETE", "run.json is absent", "Financial results reproduced: not checked")
        self.assertIn("found: results, attribution.json, overview.html", out)

    def test_missing_run_folder(self):
        self.make()
        self.check(7, "does not exist", run_dir=os.path.join(self.tmp, "no such run"))

    def test_empty_folder_is_incomplete(self):
        self.make()
        self.check(7, "run.json is absent", run_dir=self.elsewhere)

    def test_receipt_not_json(self):
        self.make()
        self.write(self.read("run.json")[:200], "run.json")
        self.check(5, "Verdict: SAVED RUN DAMAGED", "run.json is not readable JSON")

    def test_receipt_wrong_schema_or_status(self):
        self.make()
        good = self.read("run.json")
        self.receipt(lambda r: r.__setitem__("schema", "something/else"))
        self.check(5, "schema is 'something/else'")
        self.write(good, "run.json")
        self.receipt(lambda r: r.__setitem__("status", "running"))
        self.check(5, "status is 'running', expected 'complete'")
        self.write(b"[1, 2, 3]\n", "run.json")
        self.check(5, "it is not a JSON object")

    def test_receipt_missing_parts(self):
        self.make()
        good = self.read("run.json")
        for key, needle in (("matches", "matches list is missing"), ("files", "files list is missing"),
                            ("panel_list", "panel_list (file_name, sha256) is missing"), ("panel", "panel name is missing")):
            self.write(good, "run.json")
            self.receipt(lambda r: r.pop(key))
            self.check(5, needle)

    def test_receipt_drops_a_match(self):
        self.make()
        self.receipt(lambda r: r["matches"].pop())
        self.check(5, "files list does not cover exactly the match reports")

    def test_receipt_drops_a_match_and_its_file(self):
        """A receipt edited to describe a smaller run: the panel list still names three matches (inputs differ),
        and the third report is now an unlisted match file, which is the more serious finding."""
        self.make()
        def drop(r):
            m = r["matches"].pop()
            r["files"].pop(m["report"])
        self.receipt(drop)
        self.check(5, "the match set differs from the receipt", "not in the receipt ['C']",
                   "the receipt does not list: C.json.")

    def test_receipt_incorrect_tape_digest(self):
        self.make()
        self.receipt(lambda r: r["matches"][0].__setitem__("tape_sha256", "0" * 64))
        self.check(4, "A: market-data file tapes/A.csv has changed")

    def test_receipt_incorrect_parameters(self):
        self.make()
        self.receipt(lambda r: r["parameters"].__setitem__("fee_per_filled_order", "0"))
        self.check(5, "the receipt's 'parameters' does not describe this run")

    def test_receipt_incorrect_panel_name(self):
        """The receipt's name is what the overview shows; change it alone and the saved page no longer matches."""
        self.make(name="honest name")
        self.receipt(lambda r: r.__setitem__("panel", "another name"))
        out = self.check(3, "Verdict: PRESENTATION ONLY", "Financial results reproduced: yes")
        self.assertIn("overview.html differs", out)

    def test_other_engine_version(self):
        self.make()
        self.receipt(lambda r: r.__setitem__("engine_version", "9.9.9"))
        self.check(1, "Verdict: COULD NOT VERIFY", "the run was made by engine 9.9.9",
                   "not checked: this installation cannot replay that engine version")


class SavedFiles(Base):
    def test_missing_report(self):
        self.make()
        os.remove(os.path.join(self.run_dir, "results", "B.json"))
        self.check(5, "Verdict: SAVED RUN DAMAGED", "results/B.json is missing (a financial result listed in the receipt)",
                   "Saved files match their receipt: NO", "4 of 5 listed files match the receipt",
                   "Financial results reproduced: only the saved files that are present")

    def test_missing_overview(self):
        self.make()
        os.remove(os.path.join(self.run_dir, "overview.html"))
        self.check(5, "overview.html is missing (the overview page listed in the receipt)",
                   "Financial results reproduced: yes", "Displayed report matched: not checked")

    def test_missing_attribution(self):
        self.make()
        os.remove(os.path.join(self.run_dir, "attribution.json"))
        self.check(5, "attribution.json is missing")

    def test_modified_financial_result(self):
        """One digit of one saved ending balance changed, receipt left alone: it no longer matches its receipt,
        and the replay also shows which money differs."""
        self.make()
        data = self.read("results", "A.json")
        changed = data.replace(b'"10000"', b'"10900"', 1)
        self.assertNotEqual(changed, data)
        self.assertEqual(len(changed), len(data))             # same size: only the digest can tell
        self.write(changed, "results", "A.json")
        self.check(5, "results/A.json (a financial result) no longer matches its receipt",
                   "the match report results/A.json differs from the replay",
                   "Financial results reproduced: NO", "Saved files match their receipt: NO")

    def test_modified_financial_result_with_matching_receipt(self):
        """The same change with the receipt's digest rewritten to hide it: only the replay can catch it."""
        self.make()
        self.write(self.read("results", "A.json").replace(b'"10000"', b'"10900"', 1), "results", "A.json")
        self.refresh_receipt("results/A.json")
        self.check(6, "Verdict: MONEY NOT REPRODUCED", "the match report results/A.json differs from the replay",
                   "Financial results reproduced: NO", "Saved files match their receipt: yes")

    def test_modified_attribution_with_matching_receipt(self):
        self.make()
        self.write(self.read("attribution.json") + b"\n", "attribution.json")
        self.refresh_receipt("attribution.json")
        self.check(6, "the fee attribution attribution.json differs from the replay")

    def test_stale_rendered_summary(self):
        """Valid saved bytes (they match the receipt) but different wording from today's renderer."""
        self.make()
        self.edit(b"<h1>", b"<h1>An older heading: ", "overview.html")
        self.refresh_receipt("overview.html")
        out = self.check(3, "Verdict: PRESENTATION ONLY", "Financial results reproduced: yes",
                         "Saved files match their receipt: yes", "Displayed report matched: NO",
                         "earlier renderer or different wording, not different money")
        self.assertTrue(self.line(out, "4. ").endswith(": ok"))

    def test_overview_edited_after_saving(self):
        """The same wording change without the receipt: the saved page no longer matches its own receipt."""
        self.make()
        self.edit(b"<h1>", b"<h1>An older heading: ", "overview.html")
        self.check(5, "overview.html (the overview page) no longer matches its receipt",
                   "Financial results reproduced: yes", "Displayed report matched: NO")

    def test_stale_descriptive_receipt_text(self):
        self.make()
        self.receipt(lambda r: r["checks"].__setitem__(0, "an older sentence"))
        self.check(3, "the receipt's descriptive field 'checks' differs", "Financial results reproduced: yes")


class UnlistedReports(Base):
    def test_copied_report_under_a_new_name(self):
        """A legitimate report copied to results/unused-match.json: receipt, panel list and originals untouched.
        A folder-based reader would see four reports for a three-match run, so this is not a success; the
        money replay for the three listed files is still reported as reproduced."""
        self.make()
        self.write(self.read("results", "A.json"), "results", "unused-match.json")
        out = self.check(5, "Verdict: SAVED RUN DAMAGED",
                         "results/ holds 1 match file (.json) the receipt does not list: unused-match.json.",
                         "The run recorded 3 match reports",
                         "Financial results reproduced: yes",
                         "Saved files match their receipt: yes for the files the receipt lists",
                         "Unlisted match files in results: 1 (unused-match.json)",
                         "Displayed report matched: yes")
        self.assertTrue(self.line(out, "2. ").endswith(": PROBLEM"))
        self.assertTrue(self.line(out, "4. ").endswith(": ok"))
        self.assertIn("ok: 5 files listed in the receipt: all present", out)

    def test_several_unlisted_files_are_all_named(self):
        self.make()
        for name in ("zz.json", "Extra One.JSON", "empty.json", "D.json"):
            self.write(b"{}" if name != "empty.json" else b"", "results", name)
        self.write(b"a note\n", "results", "why.txt")
        self.check(5, "results/ holds 4 match files (.json) the receipt does not list: D.json, Extra One.JSON, "
                   "empty.json, zz.json.", "Unlisted match files in results: 4 (D.json, Extra One.JSON, empty.json, "
                   "zz.json)", "note: results/ also holds 1 other item that is not", "Financial results reproduced: yes")

    def test_json_output_names_them(self):
        self.make()
        self.write(self.read("results", "B.json"), "results", "unused-match.json")
        doc = json.loads(self.check(5, extra=["--json"]))
        self.assertEqual(doc["unlisted_match_files"], ["unused-match.json"])
        self.assertEqual((doc["steps"]["saved files"]["status"], doc["steps"]["money"]["status"]), ("PROBLEM", "ok"))
        os.remove(os.path.join(self.run_dir, "results", "unused-match.json"))
        self.assertEqual(json.loads(self.check(0, extra=["--json"]))["unlisted_match_files"], [])

    def test_unlisted_file_together_with_other_findings(self):
        """With a stale overview as well, both are listed and the unlisted file decides the status."""
        self.make()
        self.edit(b"<h1>", b"<h1>Old: ", "overview.html")
        self.refresh_receipt("overview.html")
        self.write(b"{}", "results", "unused-match.json")
        self.check(5, "unused-match.json", "overview.html differs", "Financial results reproduced: yes",
                   "Displayed report matched: NO")

    def test_unlisted_file_and_a_missing_listed_report(self):
        self.make()
        os.rename(os.path.join(self.run_dir, "results", "B.json"), os.path.join(self.run_dir, "results", "B old.json"))
        self.check(5, "results/B.json is missing", "does not list: B old.json.", "Saved files match their receipt: NO",
                   "Unlisted match files in results: 1 (B old.json)")


class Inputs(Base):
    def test_changed_market_data_file(self):
        self.make()
        p = os.path.join(self.src, "tapes", "A.csv")
        with open(p, "rb") as f:
            data = f.read()
        with open(p, "wb") as f:
            f.write(data.replace(b"2031-02-03,57.00,56.00", b"2031-02-03,57.00,56.01"))
        self.check(4, "Verdict: INPUTS DIFFER", "A: market-data file tapes/A.csv has changed",
                   "Saved files match their receipt: yes")

    def test_changed_market_data_with_panel_list_updated(self):
        """Tape and panel list changed together so they agree with each other, but not with the receipt."""
        self.make()
        p = os.path.join(self.src, "tapes", "A.csv")
        with open(p, "rb") as f:
            data = f.read().replace(b"2031-02-03,57.00,56.00", b"2031-02-03,57.00,46.00")
        with open(p, "wb") as f:
            f.write(data)
        with open(self.list_path, encoding="utf-8") as f:
            spec = json.load(f)
        spec["matches"][0]["sha256"] = sha(data)
        with open(self.list_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(spec, f, indent=2)
        out = self.check(4, "the panel list has changed", "A: market-data file tapes/A.csv has changed",
                         "as expected when the inputs are not the recorded ones")
        self.assertNotIn("MONEY NOT REPRODUCED", out)

    def test_missing_tape(self):
        self.make()
        os.remove(os.path.join(self.src, "tapes", "C.csv"))
        self.check(4, "C: tape tapes/C.csv is missing")

    def test_changed_manifest_whitespace_only(self):
        """Even a reformatted panel list is not the recorded one; the money still reproduces and is reported so."""
        self.make()
        with open(self.list_path, encoding="utf-8") as f:
            spec = json.load(f)
        with open(self.list_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(spec, f)
        self.check(4, "Verdict: INPUTS DIFFER", "the panel list has changed", "Financial results reproduced: yes")

    def test_changed_manifest_start_date(self):
        self.make()
        with open(self.list_path, encoding="utf-8") as f:
            spec = json.load(f)
        spec["matches"][1]["holdout_start"] = "2031-02-02"
        with open(self.list_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(spec, f, indent=2)
        self.check(4, "the panel list has changed", "B: symbol or first scored date differs from the receipt")

    def test_changed_manifest_fewer_matches(self):
        self.make()
        with open(self.list_path, encoding="utf-8") as f:
            spec = json.load(f)
        spec["matches"].pop()
        with open(self.list_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(spec, f, indent=2)
        self.check(4, "the match set differs from the receipt: not in the panel list ['C']")

    def test_missing_or_unreadable_manifest(self):
        self.make()
        self.check(4, "cannot be read", list_path=os.path.join(self.src, "no such list.json"))
        with open(self.list_path, "wb") as f:
            f.write(b"not json")
        self.check(4, "the panel list is not readable as a panel list")

    def test_wrong_panel_for_this_run(self):
        """Somebody else's panel list entirely."""
        self.make()
        other = os.path.join(self.tmp, "other panel")
        os.makedirs(os.path.join(other, "tapes"))
        data = tape_text(*FLAT).encode("utf-8")
        with open(os.path.join(other, "tapes", "Z.csv"), "wb") as f:
            f.write(data)
        with open(os.path.join(other, "inputs.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump({"matches": [{"id": "Z", "symbol": "Z", "holdout_start": START, "csv": "tapes/Z.csv",
                                    "sha256": sha(data)}]}, f)
        self.check(4, "the match set differs from the receipt", list_path=os.path.join(other, "inputs.json"))


class Usage(Base):
    def run_raw(self, *args):
        return invoke(verify.main, args, self.elsewhere)

    def test_bad_usage(self):
        self.assertEqual(self.run_raw()[0], 2)
        self.assertEqual(self.run_raw("only-one-argument")[0], 2)
        self.assertEqual(self.run_raw("a", "b", "--no-such-option")[0], 2)

    def test_help_lists_exit_statuses(self):
        code, out, _ = self.run_raw("--help")
        self.assertEqual(code, 0)
        for text in ("0 verified", "3 presentation only", "4 inputs differ", "5 saved run damaged",
                     "6 money not reproduced", "7 incomplete"):
            self.assertIn(text, " ".join(out.split()))

    def test_worst_finding_decides(self):
        """Several things wrong at once: the exit status is the most serious one, and all are listed."""
        self.make()
        self.edit(b"<h1>", b"<h1>x", "overview.html")
        self.refresh_receipt("overview.html")                 # presentation (3)
        with open(os.path.join(self.src, "tapes", "B.csv"), "ab") as f:
            f.write(b"\n")                                    # inputs (4)
        os.remove(os.path.join(self.run_dir, "results", "C.json"))   # damaged (5)
        self.check(5, "results/C.json is missing", "B: market-data file tapes/B.csv has changed")
        self.assertEqual(verify.SEVERITY, [7, 5, 1, 4, 6, 3, 0])

    def test_no_bytecode_or_temp_left_behind(self):
        self.make()
        self.check(0)
        for base, dirs, names in os.walk(self.tmp):
            self.assertNotIn("__pycache__", dirs)
            self.assertFalse([n for n in dirs + names if n.startswith("paperarena-verify-")], base)


if __name__ == "__main__":
    unittest.main()

"""Price preparation and calendar validation on generated CSV files."""
import csv
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from paperarena import arena, panel, prepare, verify
from tests.commands import invoke


# Twenty invented sessions with weekends between them. Index 0..19.
DATES = ["2032-05-03", "2032-05-04", "2032-05-05", "2032-05-06", "2032-05-07",
         "2032-05-10", "2032-05-11", "2032-05-12", "2032-05-13", "2032-05-14",
         "2032-05-17", "2032-05-18", "2032-05-19", "2032-05-20", "2032-05-21",
         "2032-05-24", "2032-05-25", "2032-05-26", "2032-05-27", "2032-05-28"]
START, END = DATES[14], DATES[17]          # Friday 21 May to Wednesday 26 May: a weekend lies inside
# ONE: two decimals. TWO: other prices, more than two decimals, trailing zeros that must survive.
ONE = [("%d.%02d" % (30 + i % 4, (17 * i) % 100), "%d.%02d" % (30 + (i + 1) % 4, (29 * i + 5) % 100)) for i in range(20)]
TWO = [("%d.%04d" % (207 - i % 5, (1234 * i + 50) % 10000), "%d.%03d0" % (206 + i % 3, (377 * i + 1) % 1000))
       for i in range(20)]


def text(rows, dates=DATES, header="Date,Open,Close", eol="\n"):
    return header + eol + "".join("%s,%s,%s%s" % (d, o, c, eol) for d, (o, c) in zip(dates, rows))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(folder):
    out = {}
    for base, dirs, names in os.walk(folder):
        for d in dirs:
            out[os.path.relpath(os.path.join(base, d), folder) + os.sep] = "dir"
        for n in names:
            p = os.path.join(base, n)
            with open(p, "rb") as f:
                out[os.path.relpath(p, folder)] = (sha(f.read()), os.stat(p).st_mtime_ns)
    return out


def expected_tape(source_bytes, start, end):
    """Independent selection: csv module, the 11 rows before start, start..end inclusive, text untouched."""
    rows = list(csv.DictReader(io.StringIO(source_bytes.decode("utf-8-sig"), newline="")))
    dates = [r["Date"] for r in rows]
    i, j = dates.index(start), dates.index(end)
    keep = rows[i - 11:j + 1]
    return ("Date,Open,Close\n" + "".join("%s,%s,%s\n" % (r["Date"], r["Open"], r["Close"]) for r in keep)).encode()


class Base(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="prepare test ")
        self.addCleanup(self._dir.cleanup)
        self.tmp = self._dir.name
        self.assertIn(" ", self.tmp)
        self.src = os.path.join(self.tmp, "my prices")
        self.out = os.path.join(self.tmp, "new panels", "first panel")
        self.elsewhere = os.path.join(self.tmp, "some other folder")
        os.mkdir(self.src), os.mkdir(self.elsewhere)

    def put(self, name, content, folder=None):
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        with open(os.path.join(folder or self.src, name), "wb") as f:
            f.write(data)
        return data

    def two_stocks(self):
        return {"ONE": self.put("ONE.csv", text(ONE)), "TWO": self.put("TWO.csv", text(TWO))}

    def command(self, *args, main=prepare.main, cwd=None):
        return invoke(main, args, cwd or self.elsewhere)

    def prep(self, *extra, start=START, end=END, out=None, src=None):
        before = snapshot(src or self.src)
        res = self.command(src or self.src, "--start", start, "--end", end, "--out", out or self.out, *extra)
        self.assertEqual(snapshot(src or self.src), before)       # the price folder is only read
        for base, dirs, _ in os.walk(self.tmp):
            self.assertFalse([d for d in dirs if d.startswith(".paperarena-preparing-")], base)
        return res

    def ok(self, *extra, **kw):
        code, out, err = self.prep(*extra, **kw)
        self.assertEqual((code, err), (0, ""), out + err)
        return out

    def refused(self, *needles, **kw):
        """Exit 1, the reasons on stderr, and nothing new anywhere in the test folder."""
        before = snapshot(self.tmp)
        code, out, err = self.prep(**kw)
        self.assertEqual(code, 1, out + err)
        self.assertEqual(out, "")
        self.assertIn("No bundle was produced. Exit status 1.", err)
        for n in needles:
            self.assertIn(n, err)
        self.assertEqual(snapshot(self.tmp), before)
        return err

    def read(self, *rel, out=None):
        with open(os.path.join(out or self.out, *rel), "rb") as f:
            return f.read()


class Bundle(Base):
    def test_warmup_constant_is_the_engines(self):
        self.assertEqual(prepare.WARMUP, arena.WARMUP)

    def test_two_stock_bundle(self):
        src = self.two_stocks()
        out = self.ok()
        self.assertEqual(sorted(os.listdir(self.out)), ["inputs.json", "prepare.json", "tapes"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "tapes"))), ["ONE.csv", "TWO.csv"])
        # dates recomputed here: indices 3..13 are warm-up, 14..17 are scored
        want_dates = DATES[3:18]
        self.assertEqual((want_dates[0], want_dates[10], want_dates[11], want_dates[-1]),
                         ("2032-05-06", "2032-05-20", "2032-05-21", "2032-05-26"))
        for sym, rows in (("ONE", ONE), ("TWO", TWO)):
            tape = self.read("tapes", sym + ".csv")
            self.assertEqual(tape, expected_tape(src[sym], START, END))
            self.assertEqual(tape, text(rows[3:18], want_dates).encode())
            self.assertNotIn(b"\r", tape)
        self.assertIn(b"2032-05-21,203.7326,208.2790\n", self.read("tapes", "TWO.csv"))   # four decimals, trailing zero
        spec = json.loads(self.read("inputs.json"))
        self.assertNotIn("synthetic", spec)
        self.assertNotIn("description", spec)
        self.assertEqual(spec["matches"], [
            {"id": s, "symbol": s, "holdout_start": START, "end": END, "rows": 15, "csv": "tapes/%s.csv" % s,
             "sha256": sha(expected_tape(src[s], START, END))} for s in ("ONE", "TWO")])
        rec = json.loads(self.read("prepare.json"))
        self.assertEqual((rec["schema"], rec["status"], rec["symbols"], rec["declared_synthetic"], rec["description"]),
                         ("paperarena.prepare.receipt/1", "complete", ["ONE", "TWO"], False, None))
        self.assertEqual(rec["selection"], {
            "start": START, "end": END, "warmup_sessions": 11, "warmup_first_date": "2032-05-06",
            "warmup_last_date": "2032-05-20", "evaluation_sessions": 4, "rows_per_tape": 15,
            "dates_sha256": sha(("\n".join(want_dates) + "\n").encode())})
        self.assertEqual(rec["panel_list"], {"path": "inputs.json", "sha256": sha(self.read("inputs.json")),
                                             "bytes": len(self.read("inputs.json"))})
        for stock, sym in zip(rec["stocks"], ("ONE", "TWO")):
            tape = self.read("tapes", sym + ".csv")
            self.assertEqual(stock["source"], {
                "file_name": sym + ".csv", "sha256": sha(src[sym]), "bytes": len(src[sym]), "rows": 20,
                "first_date": DATES[0], "last_date": DATES[-1], "rows_before_warmup_not_copied": 3,
                "rows_after_end_not_copied": 2, "other_columns_not_copied": []})
            self.assertEqual(stock["tape"], {"path": "tapes/%s.csv" % sym, "sha256": sha(tape), "bytes": len(tape),
                                             "rows": 15, "warmup_rows": 11, "evaluation_rows": 4})
        for needle in ("Prepared 2 stocks: ONE, TWO", "the symbol is the file name without .csv",
                       "scored sessions  2032-05-21 to 2032-05-26 (4 sessions)",
                       "warm-up          2032-05-06 to 2032-05-20 (11 sessions",
                       "not copied: 3 rows before the warm-up, 2 rows after the end", sha(src["TWO"]),
                       "does not show that these dates are the trading days of any exchange",
                       "No returns, signals or strategy results were computed."):
            self.assertIn(needle, out)
        whole = b"".join(self.read(*p) for p in (("inputs.json",), ("prepare.json",)))
        self.assertNotIn(self.tmp.encode(), whole)                # no absolute path, so the bundle is portable
        self.assertNotIn(b"\\\\", whole)

    def test_reproducible_in_different_directories(self):
        self.two_stocks()
        self.ok()
        other_src = os.path.join(self.tmp, "a copy elsewhere", "renamed prices")
        shutil.copytree(self.src, other_src)
        other_out = os.path.join(self.tmp, "second place", "again")
        self.ok(src=other_src, out=other_out)
        a, b = snapshot(self.out), snapshot(other_out)
        self.assertEqual({k: v[0] for k, v in a.items() if v != "dir"}, {k: v[0] for k, v in b.items() if v != "dir"})
        self.assertEqual(len(a), 5)                               # tapes/, two tapes, inputs.json, prepare.json

    def test_format_differences_in_the_source_do_not_reach_the_tape(self):
        """CRLF, a byte-order mark, other columns, spaces and blank lines at the end: accepted, recorded, and the
        tape has the same clean form with the price text untouched."""
        plain = self.put("ONE.csv", text(ONE))
        rows = ["Date,High,Close,Volume,Open"] + ["%s,999, %s ,1000,%s" % (d, c, o) for d, (o, c) in zip(DATES, TWO)]
        self.put("TWO.csv", b"\xef\xbb\xbf" + ("\r\n".join(rows) + "\r\n\r\n").encode())
        out = self.ok()
        self.assertEqual(self.read("tapes", "TWO.csv"), text(TWO[3:18], DATES[3:18]).encode())
        self.assertEqual(self.read("tapes", "ONE.csv"), expected_tape(plain, START, END))
        rec = json.loads(self.read("prepare.json"))
        self.assertEqual(rec["stocks"][1]["source"]["other_columns_not_copied"], ["High", "Volume"])
        self.assertIn("columns High, Volume", out)

    def test_precision_is_kept_exactly(self):
        odd = [("0.000100", "12345678.123456789"), ("7", "7.0"), ("007.50", "1.10")] * 7
        self.put("ODD.csv", text(odd[:20]))
        self.ok()
        tape = self.read("tapes", "ODD.csv").decode()
        self.assertEqual(tape, text(odd[3:18], DATES[3:18]))
        self.assertIn(",0.000100,12345678.123456789\n", tape)
        self.assertIn(",007.50,1.10\n", tape)

    def test_synthetic_and_description_only_when_asked(self):
        self.two_stocks()
        self.ok("--synthetic", "--description", "Invented prices: nothing here is real.")
        spec = json.loads(self.read("inputs.json"))
        self.assertIs(spec["synthetic"], True)
        self.assertEqual(spec["description"], "Invented prices: nothing here is real.")
        rec = json.loads(self.read("prepare.json"))
        self.assertEqual((rec["declared_synthetic"], rec["description"]), (True, "Invented prices: nothing here is real."))

    def test_far_future_or_old_dates_are_not_taken_as_a_hint(self):
        """2032 prices are not marked synthetic unless the user says so."""
        self.two_stocks()
        out = self.ok()
        self.assertNotIn("synthetic", out.lower())
        self.assertNotIn(b"synthetic\": true", self.read("inputs.json"))

    def test_other_files_in_the_folder_are_left_alone_and_reported(self):
        self.two_stocks()
        self.put("notes.txt", "where I got these")
        os.mkdir(os.path.join(self.src, "old"))
        self.put("BROKEN.csv", "not a price file", folder=os.path.join(self.src, "old"))
        out = self.ok()
        self.assertIn("Not price files, left alone and not used: notes.txt, old/", out)
        self.assertEqual(json.loads(self.read("prepare.json"))["symbols"], ["ONE", "TWO"])

    def test_symbols_are_sorted_and_kept_as_written(self):
        for name in ("zeta.csv", "Alpha.CSV", "BRK.B.csv", "m-1_x.csv"):
            self.put(name, text(ONE))
        self.ok()
        self.assertEqual(json.loads(self.read("prepare.json"))["symbols"], ["Alpha", "BRK.B", "m-1_x", "zeta"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "tapes"))),
                         ["Alpha.csv", "BRK.B.csv", "m-1_x.csv", "zeta.csv"])


class Boundaries(Base):
    def test_start_with_exactly_eleven_rows_before(self):
        self.two_stocks()
        self.ok(start=DATES[11], end=DATES[11])                   # one scored session, nothing unused before
        rec = json.loads(self.read("prepare.json"))
        self.assertEqual(rec["selection"]["warmup_first_date"], DATES[0])
        self.assertEqual(rec["selection"]["evaluation_sessions"], 1)
        self.assertEqual(rec["stocks"][0]["source"]["rows_before_warmup_not_copied"], 0)
        self.assertEqual(self.read("tapes", "ONE.csv"), text(ONE[0:12], DATES[0:12]).encode())

    def test_start_with_ten_rows_before(self):
        self.two_stocks()
        self.refused("ONE.csv: only 10 rows before --start 2032-05-17 (first row 2032-05-03); 11 are needed",
                     "TWO.csv: only 10 rows before", start=DATES[10])

    def test_end_on_the_last_row(self):
        self.two_stocks()
        self.ok(end=DATES[-1])
        rec = json.loads(self.read("prepare.json"))
        self.assertEqual(rec["stocks"][0]["source"]["rows_after_end_not_copied"], 0)
        self.assertTrue(self.read("tapes", "TWO.csv").decode().endswith("%s,%s,%s\n" % (DATES[-1], TWO[-1][0], TWO[-1][1])))

    def test_end_row_is_included_and_the_next_is_not(self):
        self.two_stocks()
        self.ok()
        tape = self.read("tapes", "ONE.csv").decode()
        self.assertIn(DATES[17] + ",", tape)
        self.assertNotIn(DATES[18], tape)
        self.assertIn(DATES[3] + ",", tape)
        self.assertNotIn(DATES[2], tape)

    def test_start_after_end(self):
        self.two_stocks()
        self.refused("--start 2032-05-26 is after --end 2032-05-21", start=END, end=START)

    def test_dates_that_are_not_rows(self):
        self.two_stocks()
        self.refused("ONE.csv: --start 2032-05-22 is not a date in the file (the rows on either side are 2032-05-21 "
                     "and 2032-05-24)", start="2032-05-22")       # a Saturday: not moved to Monday
        self.refused("TWO.csv: --end 2032-06-30 is not a date in the file (the file runs 2032-05-03 to 2032-05-28)",
                     end="2032-06-30")
        self.refused("--start '2032-5-21' is not a real YYYY-MM-DD date", start="2032-5-21")
        self.refused("--end '2032-02-30' is not a real YYYY-MM-DD date", end="2032-02-30")


class Calendar(Base):
    def test_missing_middle_observation_in_one_file(self):
        """TWO has no row for 13 May. Its own eleven earlier rows then reach back one more day, so the files
        disagree on two dates; both are named and nothing is filled."""
        self.put("ONE.csv", text(ONE))
        keep = [i for i in range(20) if i != 8]
        self.put("TWO.csv", text([TWO[i] for i in keep], [DATES[i] for i in keep]))
        err = self.refused("the files do not share one set of dates",
                           "2032-05-13: used by ONE; not among the selected rows of TWO",
                           "2032-05-05: used by TWO; not among the selected rows of ONE",
                           "No date is moved or filled in.")
        self.assertNotIn("2032-05-14:", err)

    def test_missing_scored_date_in_one_file(self):
        self.put("ONE.csv", text(ONE))
        keep = [i for i in range(20) if i != 15]
        self.put("TWO.csv", text([TWO[i] for i in keep], [DATES[i] for i in keep]))
        self.refused("2032-05-24: used by ONE; not among the selected rows of TWO")

    def test_one_file_ends_early(self):
        self.put("ONE.csv", text(ONE))
        self.put("TWO.csv", text(TWO[:17], DATES[:17]))
        self.refused("TWO.csv: --end 2032-05-26 is not a date in the file (the file runs 2032-05-03 to 2032-05-25)",
                     "1 other file passed, but the panel is only made when every file passes: ONE.csv")

    def test_different_calendars_before_the_window_do_not_matter(self):
        """Rows that are not selected are not compared."""
        self.put("ONE.csv", text(ONE))
        keep = [0, 2] + list(range(3, 20))
        self.put("TWO.csv", text([TWO[i] for i in keep], [DATES[i] for i in keep]))
        self.ok()


class BadFiles(Base):
    def bad(self, content, *needles):
        self.put("ONE.csv", text(ONE))
        self.put("BAD.csv", content)
        self.refused("1 price file was refused:", "1 other file passed", *needles)
        os.remove(os.path.join(self.src, "BAD.csv"))

    def lines(self, change):
        rows = ["%s,%s,%s" % (d, o, c) for d, (o, c) in zip(DATES, TWO)]
        change(rows)
        return "Date,Open,Close\n" + "\n".join(rows) + "\n"

    def test_mixed_folder_with_one_invalid_file(self):
        self.bad(self.lines(lambda r: r.__setitem__(6, "2032-05-11,abc,206.1")),
                 "BAD.csv: line 8 (2032-05-11): Open 'abc' is not a plain positive decimal")

    def test_duplicate_dates(self):
        self.bad(self.lines(lambda r: r.insert(6, r[5])), "BAD.csv: line 8: duplicate date 2032-05-10 (also on line 7)")
        self.bad(self.lines(lambda r: r.insert(9, r[5])), "BAD.csv: line 11: duplicate date 2032-05-10 (also on line 7)")
        self.bad(self.lines(lambda r: r.insert(6, "2032-05-10,1.00,2.00")), "BAD.csv: line 8: duplicate date 2032-05-10")

    def test_out_of_order(self):
        def swap(r):
            r[4], r[5] = r[5], r[4]
        self.bad(self.lines(swap), "BAD.csv: line 7: 2032-05-07 comes after 2032-05-10; rows must be in date order")

    def test_bad_values(self):
        for cell, needle in (("-5.00", "is not a plain positive decimal"), ("0.00", "Open is zero"),
                             ("1e3", "is not a plain positive decimal"), ("nan", "is not a plain positive decimal"),
                             ("$12.50", "is not a plain positive decimal"), ("12.", "is not a plain positive decimal"),
                             (".5", "is not a plain positive decimal"), ("", "Open is missing")):
            self.bad(self.lines(lambda r: r.__setitem__(2, "2032-05-05,%s,206.1" % cell)), "BAD.csv: line 4", needle)
        self.bad(self.lines(lambda r: r.__setitem__(2, "2032-05-05,1,234.50,206.1")), "line 4 has 4 values, the header has 3")
        self.bad(self.lines(lambda r: r.__setitem__(2, "2032-05-05,12.5")), "line 4 has 2 values, the header has 3")
        self.bad(self.lines(lambda r: r.__setitem__(2, '2032-05-05,"12.5",13')), "quotation marks are not supported")

    def test_bad_dates(self):
        for cell in ("2032-02-30", "05/05/2032", "2032-5-5", "20320505", ""):
            self.bad(self.lines(lambda r: r.__setitem__(2, "%s,12.5,13" % cell)),
                     "BAD.csv: line 4: date %r is not a real YYYY-MM-DD date" % cell)

    def test_bad_structure(self):
        self.bad("", "BAD.csv: the file is empty")
        self.bad("Date,Open,Close\n", "BAD.csv: the file has a header but no rows")
        self.bad(text(TWO, header="Date,Open,Adj Close"), "BAD.csv: line 1: required column Close not found")
        self.bad(text(TWO, header="date,open,close"), "required columns Date, Open, Close not found")
        self.bad(text(TWO, header="Date,Open,Close,Close").replace("\n", ",1\n").replace("Close,1", "Close", 1),
                 "line 1: column Close appears more than once")
        self.bad(self.lines(lambda r: r.insert(5, "")), "BAD.csv: line 7 is blank")
        self.bad(text(TWO).encode("utf-16"), "BAD.csv: the file is not UTF-8 text")

    def test_every_bad_file_is_reported_together(self):
        self.put("ONE.csv", text(ONE))
        self.put("B1.csv", text(TWO[:5], DATES[:5]))
        self.put("B2.csv", self.lines(lambda r: r.__setitem__(0, "2032-05-03,x,1")))
        self.refused("2 price files were refused:", "B1.csv: --start", "B1.csv: --end", "B2.csv: line 2")

    def test_empty_or_missing_folder(self):
        self.refused("no .csv files directly inside")
        self.refused("not found", src=os.path.join(self.tmp, "no such folder"))

    def test_file_names_that_cannot_be_symbols(self):
        self.put("ONE.csv", text(ONE))
        self.put("my stock.csv", text(TWO))
        self.refused("my stock.csv: the file name before .csv is the symbol")
        os.remove(os.path.join(self.src, "my stock.csv"))
        self.put("CON.csv", text(TWO))
        self.refused("CON.csv: the file name before .csv is the symbol")


class Destination(Base):
    def test_existing_unrelated_folder_keeps_its_files(self):
        self.two_stocks()
        os.makedirs(self.out)
        self.put("keep me.txt", "mine", folder=self.out)
        self.ok()
        self.assertEqual(self.read("keep me.txt"), b"mine")
        self.assertEqual(sorted(os.listdir(self.out)), ["inputs.json", "keep me.txt", "prepare.json", "tapes"])

    def test_existing_bundle_is_never_replaced(self):
        self.two_stocks()
        self.ok()
        self.refused("already holds inputs.json, tapes, prepare.json; nothing there was replaced")
        for name in ("inputs.json", "tapes", "prepare.json"):
            other = os.path.join(self.tmp, "has " + name)
            os.mkdir(other)
            os.mkdir(os.path.join(other, name)) if name == "tapes" else self.put(name, "old", folder=other)
            self.refused("already holds " + name, out=other)

    def test_failed_call_leaves_existing_folder_and_creates_nothing(self):
        self.put("ONE.csv", text(ONE[:5], DATES[:5]))
        os.makedirs(self.out)
        self.put("keep me.txt", "mine", folder=self.out)
        self.refused("ONE.csv")                                   # snapshot of everything is compared in refused()
        self.refused("ONE.csv", out=os.path.join(self.tmp, "x", "y", "z"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "x")))

    def test_destination_that_is_a_file_or_the_price_folder(self):
        self.two_stocks()
        self.put("a file", "text", folder=self.elsewhere)
        self.refused("exists and is not a folder", out=os.path.join(self.elsewhere, "a file"))
        self.refused("is the price folder or inside it", out=self.src)
        self.refused("is the price folder or inside it", out=os.path.join(self.src, "panel"))

    def test_interrupted_move_does_not_look_ready(self):
        """If moving the finished pieces into an existing folder fails part-way, what was moved is taken back:
        there is no prepare.json and no inputs.json, and the user's own file is still there."""
        self.two_stocks()
        os.makedirs(self.out)
        self.put("keep me.txt", "mine", folder=self.out)
        real = os.rename

        def failing(a, b):
            if os.path.basename(b) == "prepare.json":
                raise OSError("simulated failure")
            return real(a, b)
        with mock.patch.object(prepare.os, "rename", failing):
            with self.assertRaises(prepare.PrepareProblem) as cm:
                prepare.prepare(self.src, START, END, self.out)
        self.assertIn("could not move the finished bundle", str(cm.exception))
        self.assertEqual(os.listdir(self.out), ["keep me.txt"])
        self.assertFalse([n for n in os.listdir(os.path.dirname(self.out)) if n.startswith(".paperarena-preparing-")])

    def test_receipt_is_moved_last(self):
        self.assertEqual(prepare.OUTPUT_NAMES[-1], "prepare.json")


class WithRunnerAndVerifier(Base):
    def test_prepare_run_verify(self):
        self.two_stocks()
        self.ok("--synthetic")
        bundle_before = snapshot(self.out)
        run = os.path.join(self.tmp, "my runs", "first")
        code, out, err = self.command(os.path.join(self.out, "inputs.json"), "--out", run, main=panel.main)
        self.assertEqual(code, 0, err)
        for sym, rows in (("ONE", ONE), ("TWO", TWO)):
            with open(os.path.join(run, "results", sym + ".json"), encoding="utf-8") as f:
                rep = json.load(f)
            b = rep["manifest"]["date_bounds"]
            self.assertEqual((b["warmup_first_session"], b["warmup_last_session"], b["warmup_sessions"],
                              b["evaluation_first_session"], b["evaluation_last_session"], b["evaluation_sessions"],
                              b["sessions_before_warmup_not_used"], b["file_sessions"]),
                             ("2032-05-06", "2032-05-20", 11, START, END, 4, 0, 15))
            self.assertEqual(rep["manifest"]["input"]["file_sha256"], sha(text(rows[3:18], DATES[3:18]).encode()))
        with open(os.path.join(run, "overview.html"), encoding="utf-8") as f:
            self.assertIn("Synthetic example", f.read())
        code, out, err = self.command(os.path.join(self.out, "inputs.json"), run, main=verify.main)
        self.assertEqual(code, 0, out + err)
        self.assertIn("Verdict: VERIFIED", out)
        self.assertEqual(snapshot(self.out), bundle_before)       # running and verifying leave the bundle alone

    def test_bundle_can_be_moved_before_running(self):
        self.two_stocks()
        self.ok()
        moved = os.path.join(self.tmp, "usb stick", "panel for a friend")
        os.makedirs(os.path.dirname(moved))
        shutil.move(self.out, moved)
        shutil.rmtree(self.src)                                   # the original prices are not needed any more
        run = os.path.join(self.tmp, "run")
        self.assertEqual(self.command(os.path.join(moved, "inputs.json"), "--out", run, main=panel.main)[0], 0)
        self.assertEqual(self.command(os.path.join(moved, "inputs.json"), run, main=verify.main)[0], 0)

    def test_single_scored_session_runs(self):
        self.two_stocks()
        self.ok(start=DATES[11], end=DATES[11])
        run = os.path.join(self.tmp, "run")
        code, _, err = self.command(os.path.join(self.out, "inputs.json"), "--out", run, main=panel.main)
        self.assertEqual(code, 0, err)

class Usage(Base):
    def test_bad_usage(self):
        self.assertEqual(self.command()[0], 2)
        self.assertEqual(self.command(self.src, "--start", START, "--end", END)[0], 2)          # no --out
        self.assertEqual(self.command(self.src, "--start", START, "--out", self.out)[0], 2)     # no --end
        self.assertFalse(os.path.exists(self.out))

    def test_help(self):
        code, out, _ = self.command("--help")
        self.assertEqual(code, 0)
        self.assertIn("The file name without .csv is the symbol", " ".join(out.split()))
        self.assertIn("--synthetic", out)

    def test_description_limits(self):
        self.two_stocks()
        code, _, err = self.prep("--description", "x" * 301)
        self.assertEqual(code, 1)
        self.assertIn("--description must be one line of 1 to 300 characters", err)
        self.assertFalse(os.path.exists(self.out))

    def test_preparation_computes_no_results(self):
        """The module has no access to the engine, strategies or arithmetic on prices."""
        with open(prepare.__file__, encoding="utf-8") as f:
            source = f.read()
        code = source.split('"""', 2)[2]
        for word in ("from .", "import paperarena", "backtest", "metrics", "Decimal", "Fraction", "float(",
                     "urllib", "socket", "http", "strateg"):
            self.assertNotIn(word, code.replace("or strategy results were computed", "").replace(
                "signal or strategy comparison was computed", ""))
        self.assertIn("from __future__ import annotations", code)


# ---------------------------------------------------------------------------------------------- session calendar
def cal_text(dates, header="Date", eol="\n"):
    return header + eol + "".join(d + eol for d in dates)


# A declared schedule longer than the price files on both sides.
CAL = ["2032-04-28", "2032-04-29", "2032-04-30"] + DATES + ["2032-05-31", "2032-06-01"]


class SessionCalendar(Base):
    """--calendar: the user's declared sessions. Expected sequences are sliced from CAL by hand here."""

    def setUp(self):
        super().setUp()
        self.refs = os.path.join(self.tmp, "my references")
        os.mkdir(self.refs)
        self.cal = os.path.join(self.refs, "sessions.csv")

    def put_cal(self, dates=CAL, **kw):
        return self.put("sessions.csv", cal_text(dates, **kw), folder=self.refs)

    def drop(self, rows_, *indexes):
        keep = [i for i in range(20) if i not in indexes]
        return text([rows_[i] for i in keep], [DATES[i] for i in keep])

    def cal_refused(self, *needles, **kw):
        before = snapshot(self.tmp)
        code, out, err = self.prep("--calendar", self.cal, **kw)
        self.assertEqual((code, out), (1, ""), err)
        self.assertIn("No bundle was produced. Exit status 1.", err)
        for n in needles:
            self.assertIn(n, err)
        self.assertEqual(snapshot(self.tmp), before)              # prices, calendar and everything else untouched
        return err

    # No calendar supplied
    def test_calendar_warning_when_no_calendar_is_supplied(self):
        self.two_stocks()
        out = self.ok()
        rec = json.loads(self.read("prepare.json"))
        self.assertNotIn("calendar", rec)
        self.assertIn("or that no session is missing from all files alike", rec["calendar_note"])   # the warning stays
        self.assertIn("or that no session is missing from all files alike", out)
        self.assertNotIn("Calendar ", out)

    def test_shared_hole_passes_without_the_option(self):
        """The gap this option exists for: the same session missing from every file is not noticed."""
        self.put("ONE.csv", self.drop(ONE, 15))
        self.put("TWO.csv", self.drop(TWO, 15))
        self.ok()
        self.assertNotIn(DATES[15].encode(), self.read("tapes", "ONE.csv"))

    # --- exact match
    def test_exact_match(self):
        src = self.two_stocks()
        cal = self.put_cal()
        out = self.ok("--calendar", self.cal, "--calendar-source", "Typed by hand for this test.")
        rec = json.loads(self.read("prepare.json"))
        want = CAL[3 + 3:3 + 18]                                   # 11 declared sessions before START, START..END
        self.assertEqual((want[0], want[10], want[11], want[-1]), ("2032-05-06", "2032-05-20", START, END))
        self.assertEqual(rec["calendar"], {
            "file_name": "sessions.csv", "sha256": sha(cal), "bytes": len(cal), "declared_sessions": 25,
            "first_declared": "2032-04-28", "last_declared": "2032-06-01", "checked_first": "2032-05-06",
            "checked_last": END, "checked_sessions": 15, "warmup_sessions": 11, "evaluation_sessions": 4,
            "source": "Typed by hand for this test.", "limit": rec["calendar"]["limit"]})
        self.assertIn("not proof of any exchange's sessions", rec["calendar"]["limit"])
        self.assertIn("still passes", rec["calendar"]["limit"])
        self.assertEqual(rec["selection"]["dates_sha256"], sha(("\n".join(want) + "\n").encode()))
        self.assertIn("none missing, none extra", rec["rules"][-1])
        self.assertIn("no exchange schedule or outside price source was consulted", rec["not_done"][-1])
        self.assertNotIn(self.tmp.encode(), self.read("prepare.json"))
        for needle in ("Calendar sessions.csv  25 declared sessions  sha256 " + sha(cal),
                       "checked: every file has exactly its 15 sessions 2032-05-06 to 2032-05-26",
                       "source, as you described it: Typed by hand for this test.",
                       "not proof of any exchange's sessions"):
            self.assertIn(needle, out)
        for sym in ("ONE", "TWO"):
            self.assertEqual(self.read("tapes", sym + ".csv"), expected_tape(src[sym], START, END))

    def test_tapes_and_panel_list_are_the_same_with_and_without(self):
        self.two_stocks()
        self.put_cal()
        self.ok("--calendar", self.cal)
        plain = os.path.join(self.tmp, "plain")
        self.ok(out=plain)
        for rel in (("inputs.json",), ("tapes", "ONE.csv"), ("tapes", "TWO.csv")):
            self.assertEqual(self.read(*rel), self.read(*rel, out=plain))
        self.assertNotEqual(self.read("prepare.json"), self.read("prepare.json", out=plain))
        self.assertIsNone(json.loads(self.read("prepare.json"))["calendar"]["source"])

    def test_calendar_format_tolerances(self):
        self.two_stocks()
        rows_ = ["Note,Date"] + ["x,%s" % d for d in CAL]
        self.put("sessions.csv", b"\xef\xbb\xbf" + ("\r\n".join(rows_) + "\r\n\r\n").encode(), folder=self.refs)
        self.ok("--calendar", self.cal)
        self.assertEqual(json.loads(self.read("prepare.json"))["calendar"]["declared_sessions"], 25)

    def test_calendar_exactly_as_long_as_needed(self):
        self.two_stocks()
        self.put_cal(DATES[3:18])                                  # 11 before START and nothing after END
        self.ok("--calendar", self.cal)
        self.put_cal(DATES[4:18])                                  # one declared session short
        shutil.rmtree(self.out)
        self.cal_refused("calendar sessions.csv: only 10 declared sessions before --start 2032-05-21 "
                         "(first declared session 2032-05-07); 11 are needed for warm-up")

    # --- holes and extras
    def test_shared_hole_at_a_scored_session(self):
        self.put("ONE.csv", self.drop(ONE, 15))
        self.put("TWO.csv", self.drop(TWO, 15))
        self.put_cal()
        err = self.cal_refused("2 price files do not have exactly the sessions that calendar sessions.csv declares",
                               "2032-05-24 (scored): declared session missing from ONE, TWO (every price file)",
                               "ONE: 1 missing, 0 unexpected", "TWO: 1 missing, 0 unexpected",
                               "No date is moved or filled in.")
        self.assertNotIn("not a declared session", err)

    def test_shared_hole_in_warmup_with_older_rows_available(self):
        """Both files lack 13 May. Each still has eleven rows before the start if 5 May is pulled in, which is
        what happens without a calendar. With one, 13 May is reported and 5 May is not substituted."""
        self.put("ONE.csv", self.drop(ONE, 8))
        self.put("TWO.csv", self.drop(TWO, 8))
        self.put_cal()
        err = self.cal_refused("2032-05-13 (warm-up): declared session missing from ONE, TWO (every price file)")
        self.assertNotIn("2032-05-05", err)                        # outside the checked interval: not an "unexpected"
        plain = os.path.join(self.tmp, "plain")
        self.ok(out=plain)                                         # the silent substitution, for comparison
        self.assertIn(b"2032-05-05,", self.read("tapes", "ONE.csv", out=plain))

    def test_common_unexpected_session(self):
        """Both files have 22 May (a Saturday here) which the calendar does not declare."""
        for name, rows_ in (("ONE.csv", ONE), ("TWO.csv", TWO)):
            lines = text(rows_).splitlines()
            lines.insert(16, "2032-05-22,5.00,5.00")               # after 21 May
            self.put(name, "\n".join(lines) + "\n")
        self.put_cal()
        err = self.cal_refused("2032-05-22 (scored): not a declared session, present in ONE, TWO (every price file)",
                               "ONE: 0 missing, 1 unexpected")
        self.assertNotIn("declared session missing", err)
        plain = os.path.join(self.tmp, "plain")
        self.ok(out=plain)                                         # without a calendar the shared extra date passes
        self.assertIn(b"2032-05-22,5.00,5.00", self.read("tapes", "ONE.csv", out=plain))

    def test_different_errors_per_symbol(self):
        self.put("ONE.csv", self.drop(ONE, 5, 16))                 # lacks 10 May (warm-up) and 25 May (scored)
        lines = text(TWO).splitlines()
        lines.insert(11, "2032-05-15,9.00,9.00")                   # an extra Saturday in warm-up
        self.put("TWO.csv", "\n".join(lines) + "\n")
        self.put("OK.csv", text(ONE))
        self.put_cal()
        err = self.cal_refused("2 price files do not have exactly the sessions",
                               "2032-05-10 (warm-up): declared session missing from ONE\n",
                               "2032-05-25 (scored): declared session missing from ONE\n",
                               "2032-05-15 (warm-up): not a declared session, present in TWO\n",
                               "ONE: 2 missing, 0 unexpected", "TWO: 0 missing, 1 unexpected",
                               "1 other file passed, but the panel is only made when every file passes: OK.csv")
        self.assertNotIn("every price file", err)

    def test_file_missing_the_start_or_end_is_reported_as_a_missing_session(self):
        self.put("ONE.csv", text(ONE))
        self.put("TWO.csv", text(TWO[:17], DATES[:17]))            # ends one day before END
        self.put_cal()
        self.cal_refused("2032-05-26 (scored): declared session missing from TWO")

    def test_invalid_price_file_and_calendar_mismatch_together(self):
        self.put("ONE.csv", self.drop(ONE, 15))
        self.put("BAD.csv", "Date,Open,Close\n2032-05-03,x,1\n")
        self.put_cal()
        self.cal_refused("1 price file was refused:", "BAD.csv: line 2", "1 price file does not have exactly the sessions",
                         "2032-05-24 (scored): declared session missing from ONE")

    def test_rows_outside_the_checked_interval_are_not_compared(self):
        """Dates before the first warm-up session or after the end may differ from the calendar."""
        self.put("ONE.csv", self.drop(ONE, 1, 19))
        self.put("TWO.csv", text(TWO))
        self.put_cal()
        self.ok("--calendar", self.cal)
        rec = json.loads(self.read("prepare.json"))
        self.assertEqual(rec["stocks"][0]["source"]["rows_before_warmup_not_copied"], 2)
        self.assertEqual(rec["stocks"][0]["source"]["rows_after_end_not_copied"], 1)

    # --- the reference itself
    def test_start_or_end_missing_from_the_reference(self):
        self.two_stocks()
        self.put_cal([d for d in CAL if d != START])
        self.cal_refused("calendar sessions.csv: --start 2032-05-21 is not a declared session (the declared sessions "
                         "on either side are 2032-05-20 and 2032-05-24)")
        self.put_cal([d for d in CAL if d != END])
        self.cal_refused("calendar sessions.csv: --end 2032-05-26 is not a declared session")
        self.put_cal(CAL[:10])
        self.cal_refused("--start 2032-05-21 is not a declared session (the calendar runs 2032-04-28 to 2032-05-11)",
                         "--end 2032-05-26 is not a declared session")

    def test_duplicate_or_unordered_reference_dates(self):
        self.two_stocks()
        self.put_cal(CAL[:6] + [CAL[5]] + CAL[6:])
        self.cal_refused("calendar sessions.csv: line 8: duplicate date 2032-05-05 (also on line 7)")
        self.put_cal(CAL[:6] + [CAL[2]] + CAL[6:])
        self.cal_refused("calendar sessions.csv: line 8: duplicate date 2032-04-30 (also on line 4)")
        swapped = list(CAL)
        swapped[4], swapped[5] = swapped[5], swapped[4]
        self.put_cal(swapped)
        self.cal_refused("calendar sessions.csv: line 7: 2032-05-04 comes after 2032-05-05; dates must increase")

    def test_malformed_reference(self):
        self.two_stocks()
        for content, needle in (
                ("", "the file is empty"), ("Date\n", "the file has a header but no dates"),
                (cal_text(CAL, header="date"), "there must be a column named exactly Date"),
                (cal_text(CAL, header="Date,Date").replace("\n", ",x\n").replace("Date,x", "Date", 1), "column Date appears more than once"),
                (cal_text(CAL[:5] + ["2032-02-30"] + CAL[5:]), "line 7: date '2032-02-30' is not a real YYYY-MM-DD date"),
                (cal_text(CAL[:5] + ["05/06/2032"] + CAL[5:]), "is not a real YYYY-MM-DD date"),
                (cal_text(CAL[:5]) + "\n" + "".join(d + "\n" for d in CAL[5:]), "line 7 is blank"),
                (cal_text(CAL).replace("2032-05-06", "2032-05-06,holiday"), "has 2 values, the header has 1"),
                (cal_text(CAL).encode("utf-16"), "is not UTF-8 text")):
            self.put("sessions.csv", content, folder=self.refs)
            self.cal_refused("calendar sessions.csv: ", needle)

    def test_reference_not_found_or_misplaced(self):
        self.two_stocks()
        self.cal_refused("not found")
        self.put("sessions.csv", cal_text(CAL))                    # inside the price folder
        code, out, err = self.prep("--calendar", os.path.join(self.src, "sessions.csv"))
        self.assertEqual(code, 1)
        self.assertIn("is inside the price folder, where every .csv is read as a price file", err)
        self.assertFalse(os.path.exists(self.out))
        os.remove(os.path.join(self.src, "sessions.csv"))
        self.put_cal()
        code, out, err = self.prep("--calendar", self.cal, out=self.refs)
        self.assertEqual(code, 1)
        self.assertIn("holds the calendar", err)
        self.assertEqual(os.listdir(self.refs), ["sessions.csv"])

    def test_source_needs_a_calendar(self):
        self.two_stocks()
        code, _, err = self.prep("--calendar-source", "somewhere")
        self.assertEqual(code, 1)
        self.assertIn("--calendar-source describes a calendar, so it needs --calendar", err)
        self.put_cal()
        code, _, err = self.prep("--calendar", self.cal, "--calendar-source", "x" * 301)
        self.assertEqual(code, 1)
        self.assertIn("--calendar-source must be one line of 1 to 300 characters", err)
        self.assertFalse(os.path.exists(self.out))

    def test_failed_run_cannot_damage_existing_output(self):
        self.put("ONE.csv", self.drop(ONE, 15))
        self.put_cal()
        os.makedirs(self.out)
        self.put("keep me.txt", "mine", folder=self.out)
        self.cal_refused("declared session missing from ONE")      # the whole test folder is compared
        self.put("ONE.csv", text(ONE))
        self.ok("--calendar", self.cal)
        self.cal_refused("already holds inputs.json, tapes, prepare.json")

    # --- with the unchanged runner and verifier
    def run_and_verify(self, bundle, run):
        code, _, err = self.command(os.path.join(bundle, "inputs.json"), "--out", run, main=panel.main)
        self.assertEqual(code, 0, err)
        code, out, err = self.command(os.path.join(bundle, "inputs.json"), run, main=verify.main)
        self.assertEqual(code, 0, out + err)
        self.assertIn("Verdict: VERIFIED", out)

    def test_runner_and_verifier_accept_a_calendar_checked_bundle(self):
        self.two_stocks()
        self.put_cal()
        self.ok("--calendar", self.cal)
        before = snapshot(self.out)
        self.run_and_verify(self.out, os.path.join(self.tmp, "run"))
        self.assertEqual(snapshot(self.out), before)

    def test_unrelated_calendar_row_does_not_change_the_financial_reports(self):
        """Change a declared date outside the checked interval: the receipt records a different calendar digest,
        but the panel list, tapes, match reports and attribution are byte-identical."""
        self.two_stocks()
        self.put_cal()
        self.ok("--calendar", self.cal)
        run1 = os.path.join(self.tmp, "run 1")
        self.run_and_verify(self.out, run1)
        other_cal = [d for d in CAL if d != "2032-06-01"] + ["2032-06-02", "2032-06-03"]
        self.put_cal(other_cal)
        out2, run2 = os.path.join(self.tmp, "panel 2"), os.path.join(self.tmp, "run 2")
        self.ok("--calendar", self.cal, out=out2)
        self.run_and_verify(out2, run2)
        a, b = json.loads(self.read("prepare.json")), json.loads(self.read("prepare.json", out=out2))
        self.assertNotEqual(a["calendar"]["sha256"], b["calendar"]["sha256"])
        self.assertEqual((b["calendar"]["declared_sessions"], b["calendar"]["last_declared"]), (26, "2032-06-03"))
        self.assertEqual({k: v for k, v in a["calendar"].items() if k in ("checked_first", "checked_last", "checked_sessions")},
                         {k: v for k, v in b["calendar"].items() if k in ("checked_first", "checked_last", "checked_sessions")})
        for rel in (("inputs.json",), ("tapes", "ONE.csv"), ("tapes", "TWO.csv")):
            self.assertEqual(self.read(*rel), self.read(*rel, out=out2))
        for rel in (("results", "ONE.json"), ("results", "TWO.json"), ("attribution.json",)):
            with open(os.path.join(run1, *rel), "rb") as f1, open(os.path.join(run2, *rel), "rb") as f2:
                self.assertEqual(f1.read(), f2.read())
        # each run also verifies against the other bundle, because the panel list and tapes are the same
        self.assertEqual(self.command(os.path.join(out2, "inputs.json"), run1, main=verify.main)[0], 0)

if __name__ == "__main__":
    unittest.main()

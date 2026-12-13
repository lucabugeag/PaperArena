"""Turn a folder of your own daily price files into a panel the runner accepts.

After installation:

    paperarena prepare PRICE_FOLDER --start YYYY-MM-DD --end YYYY-MM-DD --out NEW_FOLDER

PRICE_FOLDER holds one CSV per stock with the columns Date, Open and Close.
The file name without `.csv` is the symbol (ACME.csv is ACME). --start and
--end are the first and last sessions to be scored; both must be dates that
are in every file. NEW_FOLDER receives a self-contained bundle:

    NEW_FOLDER\\inputs.json        the panel list for python -m paperarena.panel
    NEW_FOLDER\\tapes\\SYMBOL.csv   the 11 sessions before --start, then --start to --end
    NEW_FOLDER\\prepare.json       the preparation receipt, written last

What it does: reads every .csv directly inside PRICE_FOLDER, checks each row,
selects the eleven observed sessions immediately before --start (warm-up) and
every row from --start to --end inclusive, requires those dates to be the
same in every file, and copies the Date, Open and Close text of the selected
rows. Price text is copied character for character: no rounding, no padding,
no conversion through a number type that could change it.

What it never does: compute a return, a signal or a comparison; look at any
row to decide which dates to use; move a date; fill a missing row; drop a
file that fails; change or delete anything in PRICE_FOLDER; replace an
existing file; use the network.

Without --calendar, matching dates in your files is all that is checked. A
session missing from every file alike is then not noticed, and whether the
dates are the real trading days of any exchange cannot be told from the files
alone. Dates are not used to guess whether prices are real: say --synthetic
yourself when the prices are made up.

Optional: --calendar FILE names a CSV of your own with a `Date` column listing
the sessions you declare, oldest first, each once. It may cover more than the
dates used. --start and --end must be in it, the eleven declared sessions
before --start are the warm-up, and every price file must have exactly those
dates from the first warm-up session to --end: no declared session missing and
no extra date. Nothing is moved or filled in. The calendar is your declared
reference, not proof of any exchange's schedule: a mistake that the calendar
and the price files share still passes. Its name, SHA-256 and the checked
interval go into prepare.json; --calendar-source "where it came from" is
recorded too. The tapes and inputs.json are the same with or without it.

Exit status: 0 bundle written; 1 refused (reasons on the error stream, ending
with `No bundle was produced. Exit status 1.`, nothing written); 2 bad usage.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from typing import Dict, List, Optional, Tuple

WARMUP = 11                        # the arena-1 warm-up; checked against the engine in the tests, not imported
SCHEMA = "paperarena.prepare.receipt/1"
OUTPUT_NAMES = ("inputs.json", "tapes", "prepare.json")          # prepare.json is moved in last
COLUMNS = ("Date", "Open", "Close")
_SYMBOL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_RESERVED = {"con", "prn", "aux", "nul"} | {"com%d" % i for i in range(1, 10)} | {"lpt%d" % i for i in range(1, 10)}
_PRICE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
CALENDAR_NOTE = ("The selected dates are the same in every file. That is the only calendar check: it does not show "
                 "that these dates are the trading days of any exchange, or that no session is missing from all "
                 "files alike.")
MAX_LISTED = 12


class PrepareProblem(Exception):
    def __init__(self, lines):
        self.lines = [lines] if isinstance(lines, str) else list(lines)
        super().__init__("\n".join(self.lines))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _within(path: str, folder: str) -> bool:
    p, f = _real(path), _real(folder)
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def _n(n: int, one: str, many: str = "") -> str:
    return "%d %s" % (n, one if n == 1 else (many or one + "s"))


def _valid_date(text: str) -> bool:
    if not _DATE.match(text):
        return False
    try:
        datetime.date(int(text[:4]), int(text[5:7]), int(text[8:]))
    except ValueError:
        return False
    return True


def _some(items: List[str]) -> str:
    items = list(items)
    return ", ".join(items[:MAX_LISTED]) + (" and %d more" % (len(items) - MAX_LISTED) if len(items) > MAX_LISTED else "")


# ------------------------------------------------------------------ reading one file
def parse_prices(name: str, data: bytes) -> dict:
    """Check one price file completely. Returns {"rows": [(date, open text,
    close text)], "extra_columns": [...]} or raises PrepareProblem naming the
    first bad line. Strict on purpose: nothing is repaired."""
    def stop(msg):
        raise PrepareProblem("%s: %s" % (name, msg))
    if not data.strip():
        stop("the file is empty")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        stop("the file is not UTF-8 text (save it as CSV UTF-8)")
    lines = text.replace("\r\n", "\n").split("\n")
    if "\r" in "".join(lines):
        stop("the file mixes in bare carriage returns; save it with normal line endings")
    while lines and lines[-1].strip() == "":
        lines.pop()                                              # blank lines after the last row only
    if any('"' in line for line in lines):
        stop("quotation marks are not supported; export plain Date,Open,Close values")
    header = [h.strip() for h in lines[0].split(",")]
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        stop("line 1: required column%s %s not found; the header is %r (names must be exactly Date, Open, Close)"
             % ("" if len(missing) == 1 else "s", ", ".join(missing), lines[0]))
    twice = [c for c in COLUMNS if header.count(c) > 1]
    if twice:
        stop("line 1: column %s appears more than once" % twice[0])
    idx = [header.index(c) for c in COLUMNS]
    rows: List[Tuple[str, str, str]] = []
    for n, line in enumerate(lines[1:], start=2):
        if line.strip() == "":
            stop("line %d is blank; a missing row cannot be told from a missing session" % n)
        cells = [c.strip() for c in line.split(",")]
        if len(cells) != len(header):
            stop("line %d has %s, the header has %d" % (n, _n(len(cells), "value"), len(header)))
        date, open_, close = (cells[i] for i in idx)
        if not _valid_date(date):
            stop("line %d: date %r is not a real YYYY-MM-DD date" % (n, date))
        for label, value in (("Open", open_), ("Close", close)):
            if value == "":
                stop("line %d (%s): %s is missing" % (n, date, label))
            if not _PRICE.match(value):
                stop("line %d (%s): %s %r is not a plain positive decimal such as 12.5 (no signs, commas, "
                     "currency marks or exponents)" % (n, date, label, value))
            if not value.strip("0."):
                stop("line %d (%s): %s is zero; a price must be above zero" % (n, date, label))
        if rows and date == rows[-1][0]:
            stop("line %d: duplicate date %s (also on line %d)" % (n, date, n - 1))
        if rows and date < rows[-1][0]:
            earlier = [i for i, r in enumerate(rows, start=2) if r[0] == date]
            if earlier:
                stop("line %d: duplicate date %s (also on line %d)" % (n, date, earlier[0]))
            stop("line %d: %s comes after %s; rows must be in date order, oldest first" % (n, date, rows[-1][0]))
        rows.append((date, open_, close))
    if not rows:
        stop("the file has a header but no rows")
    return {"rows": rows, "extra_columns": [h for h in header if h not in COLUMNS]}


def select(name: str, rows: List[Tuple[str, str, str]], start: str, end: str) -> dict:
    """The eleven rows before `start` and the rows from `start` to `end`."""
    dates = [r[0] for r in rows]
    problems = []
    for label, day in (("start", start), ("end", end)):
        if day not in dates:
            before = [d for d in dates if d < day]
            after = [d for d in dates if d > day]
            near = ("the file runs %s to %s" % (dates[0], dates[-1]) if not (before and after) else
                    "the rows on either side are %s and %s" % (before[-1], after[0]))
            problems.append("%s: --%s %s is not a date in the file (%s); give a date that has a row"
                            % (name, label, day, near))
    if problems:
        raise PrepareProblem(problems)
    i, j = dates.index(start), dates.index(end)
    if i < WARMUP:
        raise PrepareProblem("%s: only %s before --start %s (first row %s); %d are needed for warm-up"
                             % (name, _n(i, "row"), start, dates[0], WARMUP))
    return {"warm": rows[i - WARMUP:i], "evals": rows[i:j + 1], "before": i - WARMUP, "after": len(rows) - 1 - j}


def tape_bytes(rows: List[Tuple[str, str, str]]) -> bytes:
    return ("Date,Open,Close\n" + "".join("%s,%s,%s\n" % r for r in rows)).encode("ascii")


# ------------------------------------------------------------------ optional session calendar
CALENDAR_LIMIT = ("The calendar is the user's declared session schedule, not proof of any exchange's sessions. A "
                  "mistake shared by the calendar and the price files (the same session missing from both, or the "
                  "same wrong date in both) still passes.")


def parse_calendar(name: str, data: bytes) -> List[str]:
    """The declared sessions of a calendar file: a `Date` column of unique, increasing YYYY-MM-DD dates.
    Other columns are ignored. Strict: nothing is sorted, de-duplicated or repaired."""
    def stop(msg):
        raise PrepareProblem("calendar %s: %s" % (name, msg))
    if not data.strip():
        stop("the file is empty")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        stop("the file is not UTF-8 text (save it as CSV UTF-8)")
    lines = text.replace("\r\n", "\n").split("\n")
    if "\r" in "".join(lines):
        stop("the file mixes in bare carriage returns; save it with normal line endings")
    while lines and lines[-1].strip() == "":
        lines.pop()
    if any('"' in line for line in lines):
        stop("quotation marks are not supported; list plain dates")
    header = [h.strip() for h in lines[0].split(",")]
    if header.count("Date") != 1:
        stop("line 1: %s; the header is %r" % ("there must be a column named exactly Date" if "Date" not in header
                                               else "column Date appears more than once", lines[0]))
    idx = header.index("Date")
    dates: List[str] = []
    where: Dict[str, int] = {}
    for n, line in enumerate(lines[1:], start=2):
        if line.strip() == "":
            stop("line %d is blank" % n)
        cells = [c.strip() for c in line.split(",")]
        if len(cells) != len(header):
            stop("line %d has %s, the header has %d" % (n, _n(len(cells), "value"), len(header)))
        day = cells[idx]
        if not _valid_date(day):
            stop("line %d: date %r is not a real YYYY-MM-DD date" % (n, day))
        if day in where:
            stop("line %d: duplicate date %s (also on line %d); each session is listed once" % (n, day, where[day]))
        if dates and day < dates[-1]:
            stop("line %d: %s comes after %s; dates must increase, oldest first" % (n, day, dates[-1]))
        where[day] = n
        dates.append(day)
    if not dates:
        stop("the file has a header but no dates")
    return dates


def expected_sessions(name: str, sessions: List[str], start: str, end: str) -> List[str]:
    """The 11 declared sessions before `start`, then `start` to `end`, from the calendar."""
    problems = []
    for label, day in (("start", start), ("end", end)):
        if day not in sessions:
            before = [d for d in sessions if d < day]
            after = [d for d in sessions if d > day]
            near = ("the calendar runs %s to %s" % (sessions[0], sessions[-1]) if not (before and after) else
                    "the declared sessions on either side are %s and %s" % (before[-1], after[0]))
            problems.append("calendar %s: --%s %s is not a declared session (%s)" % (name, label, day, near))
    if problems:
        raise PrepareProblem(problems)
    i, j = sessions.index(start), sessions.index(end)
    if i < WARMUP:
        raise PrepareProblem("calendar %s: only %s before --start %s (first declared session %s); %d are needed "
                             "for warm-up. Extend the calendar backwards." % (
                                 name, _n(i, "declared session"), start, sessions[0], WARMUP))
    return sessions[i - WARMUP:j + 1]


def select_by_calendar(rows: List[Tuple[str, str, str]], expected: List[str]) -> dict:
    """Compare one file with the expected sessions over the whole checked interval. Returns the selection
    when the dates are exactly the expected ones, otherwise {"missing": [...], "unexpected": [...]}."""
    first, last = expected[0], expected[-1]
    inside = [r for r in rows if first <= r[0] <= last]
    have, want = [r[0] for r in inside], set(expected)
    missing = [d for d in expected if d not in set(have)]
    unexpected = [d for d in have if d not in want]
    if missing or unexpected:
        return {"missing": missing, "unexpected": unexpected}
    return {"warm": inside[:WARMUP], "evals": inside[WARMUP:],
            "before": sum(1 for r in rows if r[0] < first), "after": sum(1 for r in rows if r[0] > last)}


# ------------------------------------------------------------------ the whole folder
def read_folder(folder: str) -> Tuple[List[Tuple[str, str]], List[str]]:
    """[(symbol, file name)] in a fixed order, and the names that are not price files."""
    if not os.path.isdir(folder):
        raise PrepareProblem("price folder %s not found (it must be a folder of .csv files)" % folder)
    found, other, problems = [], [], []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not name.lower().endswith(".csv") or not os.path.isfile(path):
            other.append(name + ("/" if os.path.isdir(path) else ""))
            continue
        stem = name[:-4]
        if not _SYMBOL.match(stem) or stem.endswith(".") or stem.split(".")[0].lower() in _RESERVED:
            problems.append("%s: the file name before .csv is the symbol and becomes a file name again, so it may "
                            "use letters, digits, '.', '_' and '-' only and must start with a letter or digit" % name)
            continue
        found.append((stem, name))
    seen: Dict[str, str] = {}
    for stem, name in found:
        if stem.casefold() in seen:
            problems.append("%s and %s differ only in letter case; they would be the same symbol"
                            % (seen[stem.casefold()], name))
        seen[stem.casefold()] = name
    if not found and not problems:
        problems.append("no .csv files directly inside %s" % folder)
    if problems:
        raise PrepareProblem(problems)
    found.sort(key=lambda t: (t[0].casefold(), t[0]))
    return found, other


def build(folder: str, start: str, end: str, synthetic: bool = False, description: Optional[str] = None,
          calendar: Optional[str] = None, calendar_source: Optional[str] = None,
          plan: Optional[dict] = None) -> dict:
    """Validate everything and return {"files": {relative path: bytes}, "receipt": dict, "other": [...]}.
    Reads only; writes nothing. Every file's problems are collected before refusing."""
    problems = []
    if calendar_source is not None and calendar is None:
        problems.append("--calendar-source describes a calendar, so it needs --calendar")
    if calendar_source is not None and (not calendar_source.strip() or len(calendar_source) > 300
                                        or "\n" in calendar_source):
        problems.append("--calendar-source must be one line of 1 to 300 characters")
    for label, day in (("start", start), ("end", end)):
        if not _valid_date(day):
            problems.append("--%s %r is not a real YYYY-MM-DD date" % (label, day))
    if not problems and start > end:
        problems.append("--start %s is after --end %s" % (start, end))
    if description is not None and (not description.strip() or len(description) > 300 or "\n" in description):
        problems.append("--description must be one line of 1 to 300 characters")
    if problems:
        raise PrepareProblem(problems)
    cal = None
    if calendar is not None:
        cal_name = os.path.basename(calendar)
        if not os.path.isfile(calendar):
            raise PrepareProblem("calendar %s not found (it must be a CSV file with a Date column)" % calendar)
        if os.path.isdir(folder) and _real(os.path.dirname(os.path.abspath(calendar))) == _real(folder):
            raise PrepareProblem("calendar %s is inside the price folder, where every .csv is read as a price file; "
                                 "keep the calendar somewhere else" % cal_name)
        try:
            with open(calendar, "rb") as f:
                cal_data = f.read()                              # read once: the digest is of exactly these bytes
        except OSError as exc:
            raise PrepareProblem("calendar %s cannot be read (%s)" % (cal_name, exc))
        sessions = parse_calendar(cal_name, cal_data)
        expected = expected_sessions(cal_name, sessions, start, end)
        cal = {"name": cal_name, "data": cal_data, "sessions": sessions, "expected": expected}
    found, other = read_folder(folder)
    if plan is not None:                                         # the planned sample, or nothing: before any price is read
        lines = plan["sample_problems"](plan["doc"], [symbol for symbol, _ in found], "the price folder")
        if lines:
            raise PrepareProblem(lines + ["  Put exactly the planned price files in one folder, or write a new plan."])
    picked = []
    mismatches: Dict[str, dict] = {}
    for symbol, name in found:
        try:
            with open(os.path.join(folder, name), "rb") as f:
                data = f.read()                                  # read once: the digest is of exactly these bytes
            parsed = parse_prices(name, data)
            if cal is None:
                sel = select(name, parsed["rows"], start, end)
            else:
                sel = select_by_calendar(parsed["rows"], cal["expected"])
                if "missing" in sel:
                    mismatches[symbol] = sel
                    continue
        except OSError as exc:
            problems.append("%s: cannot be read (%s)" % (name, exc))
            continue
        except PrepareProblem as exc:
            problems += exc.lines
            continue
        picked.append((symbol, name, data, parsed, sel))
    if problems or mismatches:
        good = [name for _, name, _, _, _ in picked]
        lines = []
        if problems:
            lines += ["%s refused:" % _n(len(found) - len(picked) - len(mismatches),
                                         "price file was", "price files were")] + ["  " + p for p in problems]
        if mismatches:
            exp = cal["expected"]
            lines.append("%s not have exactly the sessions that calendar %s declares for the %d warm-up sessions "
                         "%s to %s and the scored sessions %s to %s (%s). No date is moved or filled in." % (
                             _n(len(mismatches), "price file does", "price files do"), cal["name"], WARMUP, exp[0],
                             exp[WARMUP - 1], start, end, _n(len(exp), "declared session")))
            symbols = sorted(mismatches, key=lambda t: (t.casefold(), t))
            for kind, text in (("missing", "declared session missing from"), ("unexpected", "not a declared session, present in")):
                days = sorted(set(d for m in mismatches.values() for d in m[kind]))
                for day in days[:40]:
                    who = [s2 for s2 in symbols if day in mismatches[s2][kind]]
                    part = "warm-up" if day < start else "scored"
                    lines.append("  %s (%s): %s %s%s" % (day, part, text, _some(who),
                                                         " (every price file)" if len(who) == len(found) else ""))
                if len(days) > 40:
                    lines.append("  ... and %d more dates %s" % (len(days) - 40, kind))
            for s2 in symbols:
                lines.append("  %s: %d missing, %d unexpected" % (s2, len(mismatches[s2]["missing"]),
                                                                 len(mismatches[s2]["unexpected"])))
        if good:
            lines.append("%s passed, but the panel is only made when every file passes: %s"
                         % (_n(len(good), "other file"), _some(good)))
        raise PrepareProblem(lines)
    # one calendar for every stock: the selected dates must be identical
    calendars = {symbol: [r[0] for r in sel["warm"] + sel["evals"]] for symbol, _, _, _, sel in picked}
    if len(set(tuple(c) for c in calendars.values())) > 1:
        lines = ["the files do not share one set of dates for the %d warm-up sessions and %s to %s, so no panel "
                 "was made. No date is moved or filled in." % (WARMUP, start, end)]
        every = sorted(set(d for c in calendars.values() for d in c))
        for day in every:
            lacking = [s for s in calendars if day not in calendars[s]]
            if lacking:
                having = [s for s in calendars if day in calendars[s]]
                lines.append("  %s: used by %s; not among the selected rows of %s" % (day, _some(having), _some(lacking)))
        lines.append("  (a row missing inside one file's range pulls one earlier row into its warm-up, which shows "
                     "as a second date above)")
        raise PrepareProblem(lines)
    files: Dict[str, bytes] = {}
    matches, stocks = [], []
    for symbol, name, data, parsed, sel in picked:
        rows = sel["warm"] + sel["evals"]
        tape = tape_bytes(rows)
        rel = "tapes/%s.csv" % symbol
        files[rel] = tape
        matches.append({"id": symbol, "symbol": symbol, "holdout_start": start, "end": end, "rows": len(rows),
                        "csv": rel, "sha256": _sha(tape)})
        stocks.append({
            "symbol": symbol,
            "source": {"file_name": name, "sha256": _sha(data), "bytes": len(data), "rows": len(parsed["rows"]),
                       "first_date": parsed["rows"][0][0], "last_date": parsed["rows"][-1][0],
                       "rows_before_warmup_not_copied": sel["before"], "rows_after_end_not_copied": sel["after"],
                       "other_columns_not_copied": parsed["extra_columns"]},
            "tape": {"path": rel, "sha256": _sha(tape), "bytes": len(tape), "rows": len(rows),
                     "warmup_rows": len(sel["warm"]), "evaluation_rows": len(sel["evals"])},
        })
    panel: dict = {}
    if synthetic:
        panel["synthetic"] = True
    if description is not None:
        panel["description"] = description
    panel["note"] = "Written by paperarena prepare from local price files; prepare.json beside this file is the receipt."
    panel["matches"] = matches
    list_bytes = (json.dumps(panel, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    files["inputs.json"] = list_bytes
    dates = calendars[picked[0][0]]
    receipt = {
        "schema": SCHEMA, "status": "complete",
        "selection": {"start": start, "end": end, "warmup_sessions": WARMUP,
                      "warmup_first_date": dates[0], "warmup_last_date": dates[WARMUP - 1],
                      "evaluation_sessions": len(dates) - WARMUP, "rows_per_tape": len(dates),
                      "dates_sha256": _sha(("\n".join(dates) + "\n").encode("ascii"))},
        "declared_synthetic": bool(synthetic), "description": description,
        "symbols": [s["symbol"] for s in stocks], "stocks": stocks,
        "panel_list": {"path": "inputs.json", "sha256": _sha(list_bytes), "bytes": len(list_bytes)},
        "rules": ["symbol = file name without .csv", "only the Date, Open and Close columns are copied",
                  "price text is copied character for character",
                  "%d observed rows immediately before the start, then start to end inclusive" % WARMUP,
                  "the selected dates must be identical in every file"],
        "not_done": ["no return, signal or strategy comparison was computed",
                     "no date was moved and no missing row was filled",
                     "nothing was checked against an exchange calendar or an outside price source"],
        "calendar_note": CALENDAR_NOTE,
    }
    if cal is not None:
        if dates != cal["expected"]:
            raise PrepareProblem("internal check failed: the selected dates are not the calendar's")
        receipt["calendar"] = {
            "file_name": cal["name"], "sha256": _sha(cal["data"]), "bytes": len(cal["data"]),
            "declared_sessions": len(cal["sessions"]), "first_declared": cal["sessions"][0],
            "last_declared": cal["sessions"][-1], "checked_first": dates[0], "checked_last": dates[-1],
            "checked_sessions": len(dates), "warmup_sessions": WARMUP, "evaluation_sessions": len(dates) - WARMUP,
            "source": calendar_source, "limit": CALENDAR_LIMIT}
        receipt["rules"] = receipt["rules"] + [
            "every file has exactly the calendar's sessions from the first warm-up session to the end: none "
            "missing, none extra"]
        receipt["not_done"] = receipt["not_done"][:2] + [
            "the dates were checked against the calendar file supplied by the user and against nothing else; "
            "no exchange schedule or outside price source was consulted"]
        receipt["calendar_note"] = ("The selected dates are exactly the sessions declared in %s between %s and %s. "
                                    % (cal["name"], dates[0], dates[-1]) + CALENDAR_LIMIT)
    if plan is not None:
        doc = plan["doc"]
        receipt["plan"] = {
            "file_name": plan["name"], "sha256": plan["sha256"], "bytes": plan["bytes"], "schema": doc["schema"],
            "question": doc["question"], "symbols": doc["symbols"], "scored_start": doc["scored_start"],
            "scored_end": doc["scored_end"], "primary_candidate": doc["primary_candidate"],
            "benchmark": doc["benchmark"], "created_local": doc["created_local"],
            "digest_given_at_preparation": plan["digest_given"],
            "note": "The symbols and dates came from this plan file. Its digest here is of the file as read at "
                    "preparation; a local file and clock are not a trusted timestamp."}
    files["prepare.json"] = (json.dumps(receipt, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    return {"files": files, "receipt": receipt, "other": other}


# ------------------------------------------------------------------ writing, all or nothing
def check_destination(out_dir: str, folder: str) -> None:
    if _within(out_dir, folder):
        raise PrepareProblem("--out %s is the price folder or inside it; choose a folder elsewhere so the price "
                             "folder stays exactly as it is" % out_dir)
    if os.path.lexists(out_dir) and not os.path.isdir(out_dir):
        raise PrepareProblem("--out %s exists and is not a folder; it was left as it is" % out_dir)
    if os.path.isdir(out_dir):
        present = [n for n in OUTPUT_NAMES if os.path.lexists(os.path.join(out_dir, n))]
        if present:
            raise PrepareProblem("--out %s already holds %s; nothing there was replaced. Choose a new folder."
                                 % (out_dir, ", ".join(present)))


def _existing_ancestor(path: str) -> str:
    while not os.path.isdir(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def prepare(folder: str, start: Optional[str], end: Optional[str], out_dir: str, synthetic: bool = False,
            description: Optional[str] = None, calendar: Optional[str] = None,
            calendar_source: Optional[str] = None, plan: Optional[dict] = None) -> dict:
    """`plan` is a plan already read by paperarena.planfile.load_for_prepare (this module reads no plan itself)."""
    folder, out_dir = os.path.abspath(folder), os.path.abspath(out_dir)
    if plan is not None:
        if start is not None or end is not None:
            raise PrepareProblem("a plan already fixes the scored dates, so --start and --end cannot be given with "
                                 "--plan")
        if _within(plan["path"], out_dir):
            raise PrepareProblem("--out %s holds the plan; choose a destination elsewhere" % out_dir)
        start, end = plan["doc"]["scored_start"], plan["doc"]["scored_end"]
    elif start is None or end is None:
        raise PrepareProblem("--start and --end are needed (or --plan)")
    if not os.path.isdir(folder):
        raise PrepareProblem("price folder %s not found (it must be a folder of .csv files)" % folder)
    check_destination(out_dir, folder)
    if calendar is not None:
        calendar = os.path.abspath(calendar)
        if _within(calendar, out_dir):
            raise PrepareProblem("--out %s holds the calendar; choose a destination elsewhere" % out_dir)
    result = build(folder, start, end, synthetic, description, calendar, calendar_source, plan)   # nothing written before this
    out_parent = os.path.dirname(out_dir)
    stage_home = (out_parent if os.path.isdir(out_parent) else out_dir) if os.path.isdir(out_dir) \
        else _existing_ancestor(out_parent)
    if _within(stage_home, folder):
        raise PrepareProblem("--out %s would need a working folder inside the price folder; choose a destination "
                             "elsewhere" % out_dir)
    try:
        staging = tempfile.mkdtemp(prefix=".paperarena-preparing-", dir=stage_home)
    except OSError as exc:
        raise PrepareProblem("cannot make a working folder beside --out %s: %s" % (out_dir, exc))
    created_parents: List[str] = []
    moved: List[str] = []
    try:
        os.mkdir(os.path.join(staging, "tapes"))
        for rel, data in result["files"].items():
            with open(os.path.join(staging, *rel.split("/")), "wb") as f:
                f.write(data)
        check_destination(out_dir, folder)                               # again, right before anything is moved
        try:
            if not os.path.exists(out_dir):
                p = out_parent
                while not os.path.isdir(p):
                    created_parents.append(p)
                    p = os.path.dirname(p)
                os.makedirs(out_parent, exist_ok=True)
                os.rename(staging, out_dir)                              # one step: absent, then complete
            else:
                for item in OUTPUT_NAMES:                                # prepare.json last
                    os.rename(os.path.join(staging, item), os.path.join(out_dir, item))
                    moved.append(item)
        except OSError as exc:
            for item in moved:                                           # take back only what this call put there
                target = os.path.join(out_dir, item)
                shutil.rmtree(target) if os.path.isdir(target) else os.remove(target)
            for p in created_parents:
                try:
                    os.rmdir(p)
                except OSError:
                    pass
            raise PrepareProblem("could not move the finished bundle into --out %s: %s" % (out_dir, exc))
        return result
    finally:
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)


def summary(result: dict, out_dir: str) -> str:
    r = result["receipt"]
    sel = r["selection"]
    L = ["Prepared %s: %s" % (_n(len(r["symbols"]), "stock"), ", ".join(r["symbols"])),
         "(the symbol is the file name without .csv)",
         "scored sessions  %s to %s (%s)" % (sel["start"], sel["end"], _n(sel["evaluation_sessions"], "session")),
         "warm-up          %s to %s (%d sessions, the rows immediately before the start)"
         % (sel["warmup_first_date"], sel["warmup_last_date"], sel["warmup_sessions"]),
         "rows per tape    %d" % sel["rows_per_tape"]]
    if r["declared_synthetic"]:
        L.append("marked           synthetic (made-up prices), as you asked")
    L.append("")
    for s in r["stocks"]:
        src, tape = s["source"], s["tape"]
        L.append("%s" % s["symbol"])
        L.append("  from %s  %d rows  sha256 %s" % (src["file_name"], src["rows"], src["sha256"]))
        L.append("  to   %s  %d rows  sha256 %s" % (tape["path"], tape["rows"], tape["sha256"]))
        left = "  not copied: %s before the warm-up, %s after the end" % (
            _n(src["rows_before_warmup_not_copied"], "row"), _n(src["rows_after_end_not_copied"], "row"))
        if src["other_columns_not_copied"]:
            left += ", columns %s" % ", ".join(src["other_columns_not_copied"])
        L.append(left)
    if result["other"]:
        L.append("")
        L.append("Not price files, left alone and not used: %s" % _some(result["other"]))
    if "calendar" in r:
        c = r["calendar"]
        L += ["", "Calendar %s  %s  sha256 %s" % (c["file_name"], _n(c["declared_sessions"], "declared session"), c["sha256"]),
              "  checked: every file has exactly its %d sessions %s to %s (none missing, none extra)" % (
                  c["checked_sessions"], c["checked_first"], c["checked_last"])]
        if c["source"]:
            L.append("  source, as you described it: %s" % c["source"])
    if "plan" in r:
        pl = r["plan"]
        L += ["", "Plan %s  sha256 %s" % (pl["file_name"], pl["sha256"]),
              "  the symbols and scored dates came from the plan; the folder holds exactly the planned %s"
              % _n(len(pl["symbols"]), "stock"),
              "  primary candidate %s against %s; question: %s" % (pl["primary_candidate"], pl["benchmark"], pl["question"]),
              "  digest %s" % ("matched the one you gave" if pl["digest_given_at_preparation"] else
                               "not compared here (no --plan-digest); python -m paperarena.plan check compares it at the end")]
    L += ["", r["calendar_note"], "No returns, signals or strategy results were computed. The price folder was only read.",
          "", "Bundle written to %s (inputs.json, tapes, prepare.json)." % out_dir,
          "Next:  python -m paperarena.panel \"%s\" --out A-NEW-RUN-FOLDER" % os.path.join(out_dir, "inputs.json")]
    if "plan" in r:
        L.append("Then:  python -m paperarena.plan check YOUR-PLAN --digest THE-DIGEST-YOU-KEPT --panel \"%s\" --run THAT-RUN-FOLDER"
                 % os.path.join(out_dir, "inputs.json"))
    return "\n".join(L) + "\n"


def main(argv=None, plan_loader=None) -> int:
    ap = argparse.ArgumentParser(
        prog="paperarena prepare",
        description="Bundle a folder of Date,Open,Close price files into a panel for python -m paperarena.panel. Offline; the "
                    "price folder is only read. The file name without .csv is the symbol.",
        epilog="Exit status: 0 bundle written; 1 refused, nothing written; 2 bad usage.")
    ap.add_argument("price_folder", help="folder holding one SYMBOL.csv per stock (columns Date, Open, Close)")
    ap.add_argument("--start", metavar="YYYY-MM-DD", help="first session to score; must be a date in every file")
    ap.add_argument("--end", metavar="YYYY-MM-DD", help="last session to score; must be a date in every file")
    ap.add_argument("--plan", metavar="FILE",
                    help="optional plan written by python -m paperarena.plan new; it fixes the symbols and the scored dates, "
                         "so it replaces --start and --end")
    ap.add_argument("--plan-digest", metavar="HEX",
                    help="the plan digest you kept; with --plan, refuse unless the plan file still has it")
    ap.add_argument("--out", required=True, metavar="NEW_FOLDER", help="where to write the bundle (a new folder)")
    ap.add_argument("--synthetic", action="store_true", help="mark the panel as made-up prices (shown on the overview)")
    ap.add_argument("--description", metavar="TEXT", help="one line shown on the overview (at most 300 characters)")
    ap.add_argument("--calendar", metavar="FILE",
                    help="optional CSV with a Date column listing your declared sessions; every price file must then "
                         "have exactly those dates for the warm-up and scored sessions")
    ap.add_argument("--calendar-source", metavar="TEXT",
                    help="one line saying where the calendar came from (recorded in prepare.json)")
    args = ap.parse_args(argv)
    if args.plan is not None and (args.start is not None or args.end is not None):
        ap.error("--plan already fixes the scored dates: give either --plan, or --start and --end, not both")
    if args.plan is None and args.plan_digest is not None:
        ap.error("--plan-digest needs --plan")
    if args.plan is None and (args.start is None or args.end is None):
        ap.error("the following arguments are required: --start, --end (or --plan)")
    if args.plan is not None and plan_loader is None:
        ap.error("--plan is read by paperarena prepare; run that command")
    try:
        loaded = None
        if args.plan is not None:
            try:
                loaded = plan_loader(args.plan, args.plan_digest)
            except Exception as exc:                                     # the loader's own refusal, shown as ours
                if not hasattr(exc, "lines"):
                    raise
                raise PrepareProblem(exc.lines)
        result = prepare(args.price_folder, args.start, args.end, args.out, args.synthetic, args.description,
                         args.calendar, args.calendar_source, loaded)
    except PrepareProblem as exc:
        for line in exc.lines:
            print(("error: " if not line.startswith(" ") else "") + line, file=sys.stderr)
        print("No bundle was produced. Exit status 1.", file=sys.stderr)
        return 1
    sys.stdout.write(summary(result, os.path.abspath(args.out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Generate input panels and inspect the reports and files under test."""
import csv
import hashlib
import json
import os
import re

import paperarena
from paperarena import portfolio_run as pr

PACKAGE_DIR = os.path.dirname(paperarena.__file__)
EXAMPLE = os.path.join(PACKAGE_DIR, "examples", "shared-portfolio", "two-stock")


def tree(folder):
    out = {}
    for base, _, names in os.walk(folder):
        for name in names:
            path = os.path.join(base, name)
            with open(path, "rb") as f:
                out[os.path.relpath(path, folder)] = hashlib.sha256(f.read()).hexdigest()
    return out


def page_data(folder):
    with open(os.path.join(folder, pr.DASHBOARD), encoding="utf-8") as f:
        html = f.read()
    found = re.search(r'<script id="portfolioData" type="application/json">(.*?)</script>', html, re.S)
    return html, json.loads(found.group(1))


def write_panel(folder, tapes, start, end, digest=True):
    os.makedirs(os.path.join(folder, "tapes"))
    matches = []
    for symbol, rows in tapes.items():
        text = "Date,Open,Close\n" + "".join("%s,%s,%s\n" % r for r in rows)
        with open(os.path.join(folder, "tapes", symbol + ".csv"), "w", encoding="utf-8", newline="") as f:
            f.write(text)
        m = {"id": symbol, "symbol": symbol, "holdout_start": start, "end": end, "csv": "tapes/%s.csv" % symbol}
        if digest:
            m["sha256"] = hashlib.sha256(text.encode()).hexdigest()
        matches.append(m)
    path = os.path.join(folder, "inputs.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"description": "Test panel", "matches": matches}, f)
    return path


def half_cent_tapes():
    days = ["2001-01-%02d" % d for d in (2, 3, 4, 5, 8, 9, 10, 11, 12, 15, 16, 17, 18, 19)]
    a = [(d, "10.005", "10.005") for d in days[:10]] + [(days[10], "10.105", "10.105"), (days[11], "10.125", "10.335"),
                                                         (days[12], "10.345", "10.015"), (days[13], "10.005", "10.115")]
    b = [(d, "20", "20") for d in days[:10]] + [(days[10], "20.5", "20.5"), (days[11], "20.75", "21"),
                                                 (days[12], "21.25", "21.5"), (days[13], "21.75", "22.125")]
    return {"A": a, "B": b}, days[11], days[13]


def price_folder(folder, drop=None, extra=True):
    """The two-stock example as ordinary price files: longer than needed, with an extra column."""
    os.mkdir(folder)
    for symbol in ("A", "B"):
        with open(os.path.join(EXAMPLE, "tapes", symbol + ".csv"), encoding="utf-8") as f:
            rows = [line.split(",") for line in f.read().split("\n")[1:] if line]
        if extra:                                    # one earlier and two later sessions that must not be used
            rows = [["2000-12-29", "1090", "1090"]] + rows + [["2001-01-19", "5000", "5000"], ["2001-01-22", "1", "1"]]
        rows = [r for r in rows if (symbol, r[0]) not in (drop or ())]
        with open(os.path.join(folder, symbol + ".csv"), "w", encoding="utf-8", newline="") as f:
            f.write("Date,Open,High,Close\n" + "".join("%s,%s,9999,%s\n" % tuple(r) for r in rows))
    return folder


SESSIONS = ["2000-12-29", "2001-01-02", "2001-01-03", "2001-01-04", "2001-01-05", "2001-01-08", "2001-01-09", "2001-01-10",
            "2001-01-11", "2001-01-12", "2001-01-15", "2001-01-16", "2001-01-17", "2001-01-18", "2001-01-19", "2001-01-22"]


def state(folder):
    """Every file's digest and every entry's modification time below folder."""
    times = {}
    for base, dirs, names in os.walk(folder):
        for name in dirs + names:
            path = os.path.join(base, name)
            times[os.path.relpath(path, folder)] = os.stat(path).st_mtime_ns
    return tree(folder), times


def panel(parent, name, symbol, quotes):
    """A one-stock prepared panel: daily (open, close) text from 2001-01-01, scored from the twelfth session."""
    folder = os.path.join(parent, name)
    os.makedirs(folder)
    tape = os.path.join(folder, "tape.csv")
    with open(tape, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["Date", "Open", "Close"])
        for day, (first, last) in enumerate(quotes, 1):
            writer.writerow(["2001-01-%02d" % day, first, last])
    with open(tape, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    manifest = os.path.join(folder, "inputs.json")
    with open(manifest, "w", encoding="utf-8") as f:
        json.dump({"description": "Invented " + symbol, "synthetic": True, "matches": [
            {"id": symbol, "symbol": symbol, "holdout_start": "2001-01-12", "csv": "tape.csv",
             "end": "2001-01-%02d" % len(quotes), "sha256": digest}]}, f)
    return manifest

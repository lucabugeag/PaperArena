"""Look through saved shared runs without changing them.

scan(parent) reads the folders directly inside one parent folder and describes
each complete run made by paperarena portfolio: its name, scored
dates, stock count, the best of the three candidate strategies by net P&L after
fees (every tied strategy is named), that net, and the difference from holding
on the same run. Everything comes from the run's own shared-portfolio.json and
is recomputed here with exact Decimal arithmetic; summary.csv must agree.

Read only. Nothing is written, repaired, renamed or deleted, nothing below the
direct children is searched, links are not followed, and nothing goes online.
A folder that is not a complete, readable run is listed apart with the reason.
"""
from __future__ import annotations

import csv
import io
import json
import os
from decimal import Decimal, Inexact, InvalidOperation
from typing import List, Optional

from .portfolio_run import DASHBOARD, ENGINE_FILES, KEPT_PANEL
from .shared_portfolio import exact_money

SCHEMA = "paperarena.shared_portfolio/1"
BENCHMARK = "buy_and_hold"
CANDIDATES = ("momentum1", "sma5", "breakout10")
MAX_JSON = 512 * 1024 * 1024            # a run this size is not one of ours; do not load it into a window


class NotARun(Exception):
    """This folder is not a complete, readable saved run. The text says why."""


def money(value: Decimal, sign: bool = False) -> str:
    """Dollars with every digit kept: at least two decimals, never rounded."""
    text = format(value.copy_abs(), "f")               # abs() would round to the context's 28 digits
    whole, _, part = text.partition(".")
    part = part.rstrip("0").ljust(2, "0") if part else "00"
    groups = "{:,}".format(int(whole))
    mark = "-" if value < 0 else ("+" if sign and value > 0 else "")
    return "%s$%s.%s" % (mark, groups, part)


def _amount(row: dict, key: str, who: str) -> Decimal:
    text = row.get(key)
    if not isinstance(text, str):
        raise NotARun("shared-portfolio.json has no %s for %s" % (key, who))
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise NotARun("shared-portfolio.json has %s %r for %s, which is not a number" % (key, text, who))
    if not value.is_finite():
        raise NotARun("shared-portfolio.json has %s %r for %s, which is not a number" % (key, text, who))
    return value


def _is_date(text) -> bool:
    return isinstance(text, str) and len(text) == 10 and text[4] == text[7] == "-" and (text[:4] + text[5:7] + text[8:]).isdigit()


def describe(folder: str) -> dict:
    """One saved run, or NotARun. Reads shared-portfolio.json and summary.csv only."""
    return read_summary(folder)[0]


def read_summary(folder: str, *, dashboard_file=None) -> tuple:
    """Read the listing and summaries. An archive may place its calendar in a shared HTML file."""
    with exact_money():                              # sums and differences keep every digit of the saved amounts
        try:
            return _describe(folder, dashboard_file)
        except Inexact:
            raise NotARun("an amount in shared-portfolio.json is too long to be read exactly")


def _describe(folder: str, dashboard_file=None) -> tuple:
    if os.path.islink(folder) or not os.path.isdir(folder):
        raise NotARun("not a folder")
    dashboard_path = os.path.join(folder, DASHBOARD) if dashboard_file is None else dashboard_file
    missing = [n for n in ENGINE_FILES if not os.path.isfile(os.path.join(folder, n))]
    if not os.path.isfile(dashboard_path):
        missing.append(DASHBOARD)
    if missing:
        raise NotARun("incomplete: missing %s" % ", ".join(missing))
    path = os.path.join(folder, "shared-portfolio.json")
    try:
        if os.path.getsize(path) > MAX_JSON:
            raise NotARun("shared-portfolio.json is too large to be read here")
        with open(path, "rb") as f:
            doc = json.loads(f.read().decode("utf-8"))
        with open(os.path.join(folder, "summary.csv"), "rb") as f:
            table = list(csv.DictReader(io.StringIO(f.read().decode("utf-8"), newline="")))
        saved = os.path.getmtime(dashboard_path)
    except (OSError, ValueError, RecursionError, csv.Error) as e:
        raise NotARun("cannot be read: %s" % e)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise NotARun("shared-portfolio.json is not a shared-cash run (schema %r)" % (doc.get("schema") if isinstance(doc, dict) else None))
    summary, sessions, symbols = doc.get("summary"), doc.get("sessions"), doc.get("symbols")
    if not isinstance(summary, list) or not all(isinstance(r, dict) for r in summary):
        raise NotARun("shared-portfolio.json has no summary")
    names = [r.get("strategy") for r in summary]
    if sorted(map(str, names)) != sorted((BENCHMARK,) + CANDIDATES):
        raise NotARun("the summary does not hold exactly buy_and_hold and the three candidates")
    if not isinstance(sessions, dict) or not _is_date(sessions.get("scored_first")) or not _is_date(sessions.get("scored_last")) \
            or sessions["scored_first"] > sessions["scored_last"]:
        raise NotARun("shared-portfolio.json has no scored date range")
    if not isinstance(symbols, list) or not symbols or not all(isinstance(s, str) and s for s in symbols):
        raise NotARun("shared-portfolio.json has no stock list")
    by_name = {r["strategy"]: r for r in summary}
    nets = {name: _amount(by_name[name], "net", name) for name in (BENCHMARK,) + CANDIDATES}
    for name, net in nets.items():                               # the two files a run saved must tell one story
        if _amount(by_name[name], "ending_cash", name) - _amount(by_name[name], "starting_cash", name) != net:
            raise NotARun("%s: ending cash less starting cash is not the net in shared-portfolio.json" % name)
        rows = [r for r in table if r.get("strategy") == name]
        try:
            agrees = len(rows) == 1 and Decimal(rows[0].get("net") or "x") == net
        except InvalidOperation:
            agrees = False
        if not agrees:
            raise NotARun("summary.csv and shared-portfolio.json disagree about %s" % name)
    holding = nets[BENCHMARK]
    best = max(nets[c] for c in CANDIDATES)
    winners = [c for c in CANDIDATES if nets[c] == best]
    difference = best - holding
    listing = {
        "name": os.path.basename(os.path.normpath(folder)), "folder": os.path.abspath(folder),
        "source": "CSV folder" if os.path.isfile(os.path.join(folder, KEPT_PANEL, "prepare.json")) else "prepared panel",
        "first": sessions["scored_first"], "last": sessions["scored_last"], "stocks": len(symbols),
        "best": winners, "tie": len(winners) > 1, "net": best, "holding_net": holding, "difference": difference,
        "result": "profit" if best > 0 else ("loss" if best < 0 else "break-even"),
        "against_holding": "ahead" if difference > 0 else ("behind" if difference < 0 else "level"),
        "nets": nets, "saved": saved,
    }
    return listing, doc, table


def scan(parent: str) -> dict:
    """{"parent", "problem", "runs": [...newest first], "skipped": [(name, reason)]} for the direct children of parent."""
    result = {"parent": os.path.abspath(parent) if parent else "", "problem": None, "runs": [], "skipped": []}
    if not parent or not os.path.isdir(parent):
        result["problem"] = "The folder %s was not found. Choose the folder your runs were saved in." % (parent or "(none)")
        return result
    try:
        names = sorted(os.listdir(parent))
    except OSError as e:
        result["problem"] = "The folder %s cannot be read: %s" % (parent, e)
        return result
    for name in names:
        path = os.path.join(parent, name)
        if name.startswith(".") or os.path.islink(path) or not os.path.isdir(path):
            continue                                             # files, links and hidden working folders are not runs
        try:
            result["runs"].append(describe(path))
        except NotARun as e:
            result["skipped"].append((name, str(e)))
        except Exception as e:                                   # one odd folder must not hide the others
            result["skipped"].append((name, "cannot be read: %s: %s" % (type(e).__name__, e)))
    result["runs"].sort(key=lambda r: (-r["saved"], r["name"]))
    return result


def best_text(run: dict) -> str:
    if len(run["best"]) == len(CANDIDATES):
        return "three-way tie: " + ", ".join(run["best"])
    return ("tie: " + " and ".join(run["best"])) if run["tie"] else run["best"][0]


def net_text(run: dict) -> str:
    return "%s (%s)" % (money(run["net"], True), run["result"])


def difference_text(run: dict) -> str:
    if run["against_holding"] == "level":
        return "$0.00 (level with holding)"
    return "%s (%s holding)" % (money(run["difference"], True), {"ahead": "ahead of", "behind": "behind"}[run["against_holding"]])


def cells(run: dict) -> tuple:
    """The row shown for a run: name, scored dates, stocks, best candidate, its net after fees, against holding."""
    return (run["name"], "%s to %s" % (run["first"], run["last"]), str(run["stocks"]), best_text(run), net_text(run),
            difference_text(run))


def verdict(run: dict) -> str:
    """The same in a sentence, with the losing and tied cases spelled out."""
    who = {1: "Best candidate: %s." % run["best"][0], 2: "Two candidates tie for best: %s." % " and ".join(run["best"]),
           3: "All three candidates tie: %s." % ", ".join(run["best"])}[len(run["best"])]
    after = {"profit": "It made %s after fees." % money(run["net"]), "loss": "It lost %s after fees." % money(run["net"].copy_abs()),
             "break-even": "It broke even after fees ($0.00)."}[run["result"]]
    if len(run["best"]) > 1:
        after = after.replace("It ", "Each ", 1)
    against = {"ahead": "That is %s more than holding the same stocks (holding: %s)." % (money(run["difference"]), money(run["holding_net"], True)),
               "behind": "That is %s less than holding the same stocks (holding: %s), so no candidate beat holding."
                         % (money(run["difference"].copy_abs()), money(run["holding_net"], True)),
               "level": "That equals holding the same stocks (holding: %s), so no candidate beat holding." % money(run["holding_net"], True)}[
        run["against_holding"]]
    return "%s %s %s %s, %d stock%s, scored %s to %s, from a %s." % (
        who, after, against, run["name"], run["stocks"], "" if run["stocks"] == 1 else "s", run["first"], run["last"], run["source"])


def listing(result: dict) -> List[str]:
    """Plain lines for the command line."""
    if result["problem"]:
        return [result["problem"]]
    lines = ["Saved runs in %s" % result["parent"]]
    if not result["runs"]:
        lines.append("No complete saved runs here.")
    for run in result["runs"]:
        lines.append("  ".join(cells(run)))
    for name, reason in result["skipped"]:
        lines.append("not listed: %s (%s)" % (name, reason))
    return lines


def find(result: dict, name: str) -> Optional[dict]:
    for run in result["runs"]:
        if run["name"] == name:
            return run
    return None

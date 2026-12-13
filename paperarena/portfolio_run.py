"""Run your own shared-cash panel and save it with an offline dashboard.

This is a convenience wrapper. It does not change a rule. It calls the normal
shared-cash simulator (rules "shared-cash-1": $10,000 per strategy, ten-share
cap, $1 per filled order, the four arena-1 strategies) through its validated
panel reader, then writes one new folder per run:

    shared-portfolio.json  summary.csv  days.csv  positions.csv
    requests.csv  fills.csv  report.md      (the seven normal engine files)
    dashboard.html                          (one self-contained offline page)

A run can also start from a plain folder of daily CSVs (run_folder): the folder
goes through the normal preparer (paperarena.prepare, unchanged), and the
prepared inputs with their source hashes are kept in panel/ inside the run
folder, so the run can be replayed from panel/inputs.json.

Nothing is written unless the whole run and the page were produced in memory
first. Input files are only read. A run folder is never reused or overwritten.

Prices keep their decimal precision: all arithmetic is the simulator's exact
Decimal arithmetic, and the page receives every amount as whole-number text in
units of the smallest decimal place that occurs. The page reads that text as
BigInt, so nothing is rounded on the way to the screen whatever the size of a
price or the number of its decimal places.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import webbrowser
from decimal import Decimal
from fractions import Fraction
from typing import Dict, List, Optional

from . import prepare as bundle
from . import shared_portfolio

SCHEMA_NOTE = "paperarena.portfolio_run/1"
ENGINE_FILES = ("shared-portfolio.json", "summary.csv", "days.csv", "positions.csv", "requests.csv",
                "fills.csv", "report.md")
DASHBOARD = "dashboard.html"
KEPT_PANEL = "panel"                 # a folder run keeps its prepared inputs here, inside the run folder
PAGE_NAME = {"buy_and_hold": "buy_hold"}
_HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE_PANEL = os.path.join(_HERE, "examples", "shared-portfolio", "two-stock", "inputs.json")
_folder_lock = threading.Lock()


class RunProblem(Exception):
    """The run could not be completed. Nothing was left behind."""


def explain_cash_deficit(error: AssertionError) -> str:
    """Translate the opening cash guard while preserving unexpected engine failures."""
    if error.args != ("cash went negative",):
        raise error
    return ("The cash account could not cover the $1 order fees on its opening sales, "
            "even after adding the sale proceeds. The simulation stopped at that open.")


# ------------------------------------------------------------ dashboard data
def _decimals(doc: dict, closes: Dict[tuple, Decimal], opens: Optional[Dict[tuple, Decimal]] = None) -> int:
    most = 2
    def see(text):
        nonlocal most
        # Fixed-point formatting preserves every input digit regardless of Decimal's arithmetic context.
        fraction = format(Decimal(str(text)), "f").partition(".")[2].rstrip("0")
        most = max(most, len(fraction))
    see(doc["parameters"]["starting_cash_per_strategy"])
    for book in doc["strategies"].values():
        for fill in book["fills"]:
            see(fill["price"]); see(fill["fee"]); see(fill["cash_after"])
        for day in book["days"]:
            see(day["cash"]); see(day["closing_equity"]); see(day["cash_after_exits"])
    for value in closes.values():
        see(value)
    for value in (opens or {}).values():
        see(value)
    return most


def page_study(doc: dict, closes: Dict[tuple, Decimal], title: str, label: str,
               opens: Optional[Dict[tuple, Decimal]] = None, warm: Optional[Dict[str, list]] = None) -> dict:
    """The page's data for one run, in whole units of 10**-decimals dollars.

    With `opens` (the tape's open print for every scored date and stock) each position also carries its
    open, which lets the page split a day into the overnight move, the open-to-close move and fees. That
    split is checked here against every day's change in closing equity before any page is written."""
    decimals = _decimals(doc, closes, {**(opens or {}), **{("warm", s, d): c for s, rows in (warm or {}).items() for d, c in rows}})
    unit = 10 ** decimals

    def units(value) -> int:
        amount = Decimal(str(value))
        if not amount.is_finite():
            raise RunProblem("an amount does not fit the dashboard's exact units: %s" % value)
        numerator, denominator = amount.as_integer_ratio()
        whole, remainder = divmod(numerator * unit, denominator)
        if remainder:
            raise RunProblem("an amount does not fit the dashboard's exact units: %s" % value)
        return whole

    start = units(doc["parameters"]["starting_cash_per_strategy"])
    models = {}
    for name, book in doc["strategies"].items():
        fills_by_day: Dict[str, list] = {}
        for f in book["fills"]:
            signed = f["qty"] if f["side"] == "buy" else -f["qty"]
            fills_by_day.setdefault(f["date"], []).append(
                {"session": f["session"], "symbol": f["symbol"], "shares": signed, "price": units(f["price"]), "fee": units(f["fee"])})
        previous_value: Dict[str, int] = {}
        attribution: Dict[str, int] = {s: 0 for s in doc["symbols"]}
        previous_equity, days = start, []
        held: Dict[str, int] = {}                    # shares at the previous close
        last_close: Dict[str, int] = {}
        for day in book["days"]:
            date = day["date"]
            shares = dict(day["shares"])
            cash = units(day["cash"])
            for sale in day["liquidation"]:
                shares[sale["symbol"]] -= sale["qty"]
                cash += sale["qty"] * units(sale["price"]) - units(sale["fee"])
            granted = {r["symbol"]: r["granted"] for r in day["requests"]}
            change: Dict[str, int] = {}
            for f in fills_by_day.get(date, []):
                change[f["symbol"]] = change.get(f["symbol"], 0) - (f["shares"] * f["price"] + f["fee"])
            stocks = []
            for symbol in sorted(shares):
                close = units(closes[date, symbol])
                value = shares[symbol] * close
                pnl = change.get(symbol, 0) + value - previous_value.get(symbol, 0)
                previous_value[symbol] = value
                attribution[symbol] += pnl
                stocks.append({"symbol": symbol, "target": day["targets"][symbol] == "long", "allocated": granted.get(symbol),
                               "shares": shares[symbol], "close": close, "value": value, "pnl": pnl})
                if opens is not None:
                    stocks[-1]["open"] = units(opens[date, symbol])
            equity = units(day["closing_equity"])
            if opens is not None:
                # overnight: shares held at the previous close times (open - previous close);
                # session: shares held after the opening orders times (close - open); fees: every order that day.
                todays = fills_by_day.get(date, [])
                after_open = dict(held)
                for f in todays:
                    if f["session"] == "open":
                        after_open[f["symbol"]] = after_open.get(f["symbol"], 0) + f["shares"]
                    elif f["session"] != "close":
                        raise RunProblem("%s %s: a fill is neither at the open nor at the close" % (name, date))
                overnight = sum(held.get(p["symbol"], 0) * (p["open"] - last_close.get(p["symbol"], p["open"])) for p in stocks)
                session = sum(after_open.get(p["symbol"], 0) * (p["close"] - p["open"]) for p in stocks)
                if overnight + session - sum(f["fee"] for f in todays) != equity - previous_equity:
                    raise RunProblem("%s %s: overnight move, open-to-close move and fees do not add up to the day's "
                                     "change in closing equity; no dashboard was written" % (name, date))
                held = {p["symbol"]: p["shares"] for p in stocks}
                last_close = {p["symbol"]: p["close"] for p in stocks}
            if sum(s["pnl"] for s in stocks) != equity - previous_equity or cash + sum(s["value"] for s in stocks) != equity:
                raise RunProblem("%s %s: the day does not reconcile; no dashboard was written" % (name, date))
            days.append({"date": date, "cash": cash, "equity": equity, "pnl": equity - previous_equity, "stocks": stocks,
                         "fills": fills_by_day.get(date, []), "buying_cash": units(day["cash_after_exits"])})
            previous_equity = equity
        summary = book["summary"]
        net, fees, gross = units(summary["net"]), units(summary["fees"]), units(summary["gross_price_pnl"])
        if sum(attribution.values()) != net or previous_equity - start != net or gross - fees != net \
                or sum(f["fee"] for d in days for f in d["fills"]) != fees:
            raise RunProblem("%s: totals do not reconcile; no dashboard was written" % name)
        fall = book["drawdown"]["largest_percent_fall"]
        peak, amount = units(fall["peak"]), units(fall["amount"])
        recovery = next((d["date"] for d in days if fall["trough_at"] != "start" and d["date"] > fall["trough_at"]
                         and d["equity"] >= peak), None)
        models[PAGE_NAME.get(name, name)] = {
            "days": days, "net": net, "gross": gross, "fees": fees, "drawdown": float(Fraction(amount, peak)) if amount else 0,
            "episode": {"peakDate": fall["peak_at"], "lowDate": fall["trough_at"], "recoveryDate": recovery,
                        "peak": peak, "low": units(fall["trough"]), "fall": amount},
            "attribution": attribution}
    study = {"title": title, "local": label, "exact": True, "unit": str(unit), "models": _as_text(models), "orders": {}}
    # What was fixed before the first open, exactly as the report records it. The opening exercise reads only this
    # for its starting cash, cap and fee, so it never has to look at a fill or an after-sale balance. Kept whether
    # or not warm-up closes are supplied.
    study["config"] = {"start": str(start), "cap": doc["parameters"]["share_cap_per_stock"],
                       "fee": str(units(doc["parameters"]["fee_per_filled_order"])),
                       "rules": doc.get("rules", {}).get("version")}
    if warm:
        # the closes saved from before the scored period, with the cap and fee, so the page can show why each
        # stock was bought, sold, held or left in cash; the page recomputes each signal and checks it against the
        # saved target. Each stock keeps its own history: on a session it has no close for, its entry is null,
        # and the page then uses only the unbroken run of closes that ends at the last of these sessions.
        first, last = doc["sessions"]["warmup_first"], doc["sessions"]["warmup_last"]
        dates = sorted({first, last} | {d for rows in warm.values() for d, _ in rows if first <= d <= last})
        if len(dates) < doc["parameters"]["warmup_sessions"]:
            # All stocks lack at least one interior session. Without the exchange calendar a date gap
            # could contain it. Calendar-adjacent dates at the end still form a provable price history.
            keep = len(dates) - 1
            while keep and (datetime.date.fromisoformat(dates[keep]) -
                            datetime.date.fromisoformat(dates[keep - 1])).days == 1:
                keep -= 1
            dates = dates[keep:]
        closes_by = {s: {d: c for d, c in rows} for s, rows in warm.items()}
        study["warm"] = {"dates": dates, "closes": {s: [str(units(have[d])) if d in have else None for d in dates]
                                                     for s, have in sorted(closes_by.items())}}
        study["cap"] = doc["parameters"]["share_cap_per_stock"]
        study["fee"] = str(units(doc["parameters"]["fee_per_filled_order"]))
    return study


_AMOUNTS = frozenset(("cash", "equity", "pnl", "buying_cash", "close", "open", "value", "price", "fee", "net", "gross", "fees", "peak", "low", "fall"))


def _as_text(node, key=None, inside=None):
    """Amounts leave as whole-number text so the page reads them as BigInt; share counts and flags stay as they are."""
    if isinstance(node, dict):
        return {k: _as_text(v, k, key) for k, v in node.items()}
    if isinstance(node, list):
        return [_as_text(v, key, inside) for v in node]
    if isinstance(node, bool) or not isinstance(node, int):
        return node
    return str(node) if (key in _AMOUNTS or inside == "attribution") else node



def page_html(study: dict, sources: Optional[str] = None, *, heading: str = "Local shared run") -> str:
    """One self-contained page from the shared dashboard sources, holding only this run."""
    sources = sources or os.path.join(_HERE, "assets")
    parts = {}
    for token, name in (("LAYOUT", "shared_layout.html"), ("APP", "shared_app.js"), ("STYLE", "style.css"),
                        ("BUILDER", "builder.html"), ("BUILDER_STYLE", "builder.css"),
                        ("ENGINE", "builder_engine.js"), ("UI", "builder_ui.js")):
        try:
            with open(os.path.join(sources, name), encoding="utf-8") as f:
                parts[token] = f.read()
        except OSError as e:
            raise RunProblem("the dashboard source %s cannot be read: %s" % (name, e))
    html = parts.pop("LAYOUT").replace("<!--BUILDER-->", parts["BUILDER"])
    parts["APP"] = "\n".join((parts["ENGINE"], parts["UI"], parts["APP"]))
    parts["STYLE"] += "\n" + parts["BUILDER_STYLE"]
    for token in ("DATA", "APP", "STYLE"):
        if html.count("<!--%s-->" % token) != 1:
            raise RunProblem("the dashboard layout has no single %s slot" % token)
    html = re.sub(r'\s+href="(?!data:)[^"#?][^"]*"', "", html)              # no link may leave this file
    from html import escape
    html = html.replace("<title>PaperArena | Shared portfolio</title>", "<title>PaperArena | " + escape(heading) + "</title>")
    html = html.replace("<h1>Shared portfolio</h1>", "<h1>" + escape(heading) + "</h1>")
    parts["DATA"] = json.dumps({"local-run": study}, separators=(",", ":")).replace("<", "\\u003c")
    parts["COVERAGE"] = ""
    parts["FEES"] = "{}"
    return re.sub(r"<!--(DATA|APP|STYLE|COVERAGE|FEES)-->", lambda m: parts[m.group(1)], html)


# ------------------------------------------------------------------- the run
INVENTED = "Prices declared invented by the user (synthetic in inputs.json); they are not market data."
SUPPLIED = "Prices supplied by the user; they were not checked against any market source."


def prepare(panel: str, sources: Optional[str] = None, label: str = "", origin: Optional[str] = None,
            *, historical_note: Optional[str] = None) -> Dict[str, str]:
    """Everything a run folder will hold, as text, with nothing written yet."""
    files, study, heading = replay(panel, label, origin, historical_note=historical_note)
    files[DASHBOARD] = page_html(study, sources, heading=heading)
    return files


def replay(panel: str, label: str = "", origin: Optional[str] = None,
           *, historical_note: Optional[str] = None) -> tuple:
    """The run itself, before any page is laid out: (the seven engine files as text, the page's data, the heading).

    prepare() adds the page to this; `--verify` compares a saved folder with it. Only reads."""
    if not panel or not os.path.isfile(panel):
        raise RunProblem("choose a prepared panel file (inputs.json); %r is not a file" % (panel or ""))
    try:
        tapes, start, inputs, description, synthetic = shared_portfolio.read_panel_with_source(panel)
        doc = shared_portfolio.build(shared_portfolio.run_portfolio(tapes, start), inputs, description, "")
    except shared_portfolio.PortfolioProblem as e:
        raise RunProblem(str(e))
    except AssertionError as e:
        raise RunProblem(explain_cash_deficit(e)) from e
    scored = set(doc["strategies"]["buy_and_hold"]["days"][i]["date"] for i in range(len(doc["strategies"]["buy_and_hold"]["days"])))
    closes = {(d, s): c for s, rows in tapes.items() for d, _, c in rows if d in scored}
    opens = {(d, s): o for s, rows in tapes.items() for d, o, _ in rows if d in scored}
    first, last = doc["sessions"]["warmup_first"], doc["sessions"]["warmup_last"]
    warm = {s: [(d, c) for d, _, c in rows if first <= d <= last] for s, rows in tapes.items()}
    title = description or "Local shared run"
    note = "%s Local run%s from %s. Simulated with $10,000 per strategy and $1 per filled order." % (
        INVENTED if synthetic else SUPPLIED, " " + label if label else "",
        origin or os.path.basename(os.path.dirname(os.path.abspath(panel))) + "/" + os.path.basename(panel))
    files = dict(shared_portfolio.outputs(doc))
    if tuple(sorted(files)) != tuple(sorted(ENGINE_FILES)):
        raise RunProblem("the simulator did not return its seven normal files")
    if historical_note:
        return files, page_study(doc, closes, description or "Historical replay", historical_note, opens, warm), "Paper portfolio"
    return files, page_study(doc, closes, title, note, opens, warm), "Local shared run"


def _inside(folder: str, panel: str) -> bool:
    base = os.path.normcase(os.path.dirname(os.path.realpath(panel)))
    folder = os.path.normcase(os.path.realpath(folder))
    return folder == base or folder.startswith(base + os.sep)


def run(panel: str, destination: str, name: Optional[str] = None, sources: Optional[str] = None,
        now: Optional[datetime.datetime] = None) -> str:
    """Run the panel and return the new run folder. Raises RunProblem and leaves nothing behind on failure."""
    if not destination or not os.path.isdir(destination):
        raise RunProblem("choose an existing destination folder; %r is not a folder" % (destination or ""))
    if panel and os.path.isfile(panel) and _inside(destination, panel):
        raise RunProblem("the destination is inside the panel's own folder; choose another place so inputs stay untouched")
    _check_name(name)
    stem = name or "shared-run-" + (now or datetime.datetime.now()).strftime("%Y%m%d-%H%M%S")
    folder = None
    with _folder_lock:                              # threads of one program; os.mkdir settles separate programs
        for n in range(1, 1000):
            candidate = os.path.join(os.path.abspath(destination), stem if n == 1 else "%s-%d" % (stem, n))
            try:
                os.mkdir(candidate)
                folder = candidate
                break
            except FileExistsError:
                if name is not None:
                    raise RunProblem("%s already exists; a run is never overwritten" % candidate)
            except OSError as e:
                raise RunProblem("cannot create a folder in %s: %s" % (destination, e))
    if folder is None:
        raise RunProblem("too many runs share the name %s" % stem)
    written: List[str] = []
    try:
        files = prepare(panel, sources, os.path.basename(folder))
        for filename in ENGINE_FILES + (DASHBOARD,):          # the page last: its presence marks a complete run
            path = os.path.join(folder, filename)
            with open(path, "x", encoding="utf-8", newline="") as f:
                written.append(path)
                f.write(files[filename])
    except BaseException as e:
        for path in written:
            try:
                os.remove(path)
            except OSError:
                pass
        try:
            os.rmdir(folder)
        except OSError:
            pass
        if isinstance(e, RunProblem):
            raise
        if isinstance(e, OSError):
            raise RunProblem("could not write the run: %s" % e)
        raise
    return folder


# ------------------------------------------------- a run from a folder of CSVs
_WORDS = (("--calendar-source", "the calendar description"), ("--calendar", "the calendar file"),
          ("--start", "the first scored date"), ("--end", "the last scored date"), ("--out", "the run folder"))


def _plain(problem: "bundle.PrepareProblem") -> str:
    """The preparer's own refusal, with its command-line option names put in words."""
    text = "\n".join(problem.lines)
    for option, words in _WORDS:
        text = text.replace(option, words)
    return text


def _check_name(name: Optional[str]) -> None:
    if name is not None and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,79}", name) or name.endswith((".", " "))):
        raise RunProblem("the run name may use letters, digits, spaces, dots, dashes, underscores and brackets")


def run_folder(prices: str, start: str, end: str, destination: str, synthetic: bool = False,
               calendar: Optional[str] = None, name: Optional[str] = None, sources: Optional[str] = None,
               now: Optional[datetime.datetime] = None, *, historical_note: Optional[str] = None) -> str:
    """Prepare a folder of daily CSVs with the normal preparer, run it, and return the new run folder.

    The run folder holds panel/ (inputs.json, tapes, prepare.json: the prepared inputs with their source
    hashes), the seven engine files and the dashboard. Everything is built in a working folder beside the
    result and moved into place in one step, so a refusal, a failure or a closed window leaves no run folder.
    The price folder and the calendar are only read."""
    if not prices or not os.path.isdir(prices):
        raise RunProblem("choose the folder that holds your daily price CSVs; %r is not a folder" % (prices or ""))
    if not destination or not os.path.isdir(destination):
        raise RunProblem("choose an existing destination folder; %r is not a folder" % (destination or ""))
    if bundle._within(destination, prices):
        raise RunProblem("the destination is the price folder or inside it; choose another place so your price files stay untouched")
    if calendar is not None and not os.path.isfile(calendar):
        raise RunProblem("the calendar %r is not a file; choose a CSV with a Date column or leave it empty" % calendar)
    _check_name(name)
    start, end = (start or "").strip(), (end or "").strip()
    if not start or not end:
        raise RunProblem("give the first and the last scored date as YYYY-MM-DD")
    destination = os.path.abspath(destination)
    try:
        staging = tempfile.mkdtemp(prefix=".paperarena-run-working-", dir=destination)
    except OSError as e:
        raise RunProblem("cannot create a folder in %s: %s" % (destination, e))
    try:
        kept = os.path.join(staging, KEPT_PANEL)
        try:
            bundle.prepare(prices, start, end, kept, synthetic=synthetic, calendar=calendar)
        except bundle.PrepareProblem as e:
            raise RunProblem("the price folder was not accepted, so no run was made.\n" + _plain(e))
        origin = "the price folder %s, scored %s to %s; its prepared inputs are kept in %s/ beside this page" % (
            os.path.basename(os.path.abspath(prices)), start, end, KEPT_PANEL)
        stem = name or "shared-run-" + (now or datetime.datetime.now()).strftime("%Y%m%d-%H%M%S")
        written = False
        with _folder_lock:
            for n in range(1, 1000):
                candidate = os.path.join(destination, stem if n == 1 else "%s-%d" % (stem, n))
                if os.path.lexists(candidate):
                    if name is not None:
                        raise RunProblem("%s already exists; a run is never overwritten" % candidate)
                    continue
                if not written or n > 1:                     # the page names its own folder
                    files = prepare(os.path.join(kept, "inputs.json"), sources, os.path.basename(candidate),
                                    origin, historical_note=historical_note)
                    for filename in ENGINE_FILES + (DASHBOARD,):
                        with open(os.path.join(staging, filename), "w", encoding="utf-8", newline="") as f:
                            f.write(files[filename])
                    written = True
                for attempt in range(6):
                    try:
                        os.rename(staging, candidate)        # one step: absent, then complete
                        return candidate
                    except OSError as e:
                        if os.path.lexists(candidate):       # another run took the name first
                            if name is not None:
                                raise RunProblem("%s already exists; a run is never overwritten" % candidate)
                            break
                        if not isinstance(e, PermissionError) or attempt == 5:
                            raise RunProblem("could not save the run in %s: %s" % (destination, e))
                        time.sleep(0.25)                     # a scanner or sync tool may hold a new file briefly
        raise RunProblem("too many runs share the name %s" % stem)
    except OSError as e:
        raise RunProblem("could not write the run: %s" % e)
    finally:
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)


def prepared_lines(folder: str) -> List[str]:
    """What a folder run prepared, read from its kept receipt; empty for a run from a prepared panel."""
    try:
        with open(os.path.join(folder, KEPT_PANEL, "prepare.json"), encoding="utf-8") as f:
            r = json.load(f)
        sel = r["selection"]
        lines = ["prepared %d stock%s (%s), scored %s to %s (%d sessions) after %d warm-up sessions from %s" % (
            len(r["symbols"]), "" if len(r["symbols"]) == 1 else "s", ", ".join(r["symbols"]), sel["start"], sel["end"],
            sel["evaluation_sessions"], sel["warmup_sessions"], sel["warmup_first_date"])]
        if r.get("declared_synthetic"):
            lines.append("marked as invented (synthetic) prices")
        if "calendar" in r:
            lines.append("every file has exactly the sessions of calendar %s (none missing, none extra)" % r["calendar"]["file_name"])
        else:
            lines.append("no calendar was given: the files share the same dates, but a day missing from all of them would not be noticed")
        lines.append("prepared inputs kept in %s" % os.path.join(folder, KEPT_PANEL))
        return lines
    except (OSError, ValueError, KeyError, TypeError):
        return []


class Runner:
    """One run at a time for a window: a second start while one is running is ignored."""

    def __init__(self, work=run, folder_work=run_folder):
        self._work, self._folder_work, self._busy, self._guard = work, folder_work, False, threading.Lock()

    @property
    def busy(self) -> bool:
        return self._busy

    def start(self, panel: str, destination: str, done) -> bool:
        """Begin a run on another thread; done(folder, error) is called from it. False if one is already running."""
        return self._begin(lambda: self._work(panel, destination), done)

    def start_folder(self, prices: str, start: str, end: str, destination: str, done, synthetic: bool = False,
                     calendar: Optional[str] = None) -> bool:
        """The same for a folder of daily CSVs: prepared, run and saved as one new folder, or not at all."""
        return self._begin(lambda: self._folder_work(prices, start, end, destination, synthetic=synthetic,
                                                     calendar=calendar), done)

    def _begin(self, work, done) -> bool:
        with self._guard:
            if self._busy:
                return False
            self._busy = True

        def body():
            folder = error = None
            try:
                folder = work()
            except RunProblem as e:
                error = str(e)
            except Exception as e:                           # never let a window hang on an unexpected error
                error = "unexpected error, nothing was saved: %s: %s" % (type(e).__name__, e)
            finally:
                with self._guard:
                    self._busy = False
            done(folder, error)

        # Closing the window may end the main loop while the files are being
        # saved. Let the worker finish writing or cleaning up before exit.
        threading.Thread(target=body, daemon=False).start()
        return True


def summary_lines(folder: str) -> List[str]:
    with open(os.path.join(folder, "shared-portfolio.json"), encoding="utf-8") as f:
        doc = json.load(f)
    return ["%-13s ending balance $%s  net $%s  fees $%s" % (r["strategy"], r["ending_cash"], r["net"], r["fees"]) for r in doc["summary"]]


def open_dashboard(folder: str) -> str:
    import pathlib
    path = os.path.join(folder, DASHBOARD)
    if not webbrowser.open(pathlib.Path(path).resolve().as_uri()):
        raise OSError("the default browser did not accept the file. Open %s directly." % path)
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="paperarena portfolio", description="Run a prepared panel, or a folder of daily price CSVs, "
                                 "with one shared $10,000 balance per strategy and save a new folder with the seven engine "
                                 "files and an offline dashboard. Paper simulation only.")
    ap.add_argument("--panel", help="prepared panel file (inputs.json); with --verify, the panel the saved run was made from")
    ap.add_argument("--example", action="store_true", help="use the bundled two-stock example panel")
    ap.add_argument("--prices", help="folder of daily price CSVs (SYMBOL.csv with Date, Open, Close); needs --start and --end")
    ap.add_argument("--start", help="first scored date, YYYY-MM-DD (with --prices)")
    ap.add_argument("--end", help="last scored date, YYYY-MM-DD (with --prices)")
    ap.add_argument("--synthetic", action="store_true", help="mark the prices as invented (with --prices)")
    ap.add_argument("--calendar", help="optional CSV of declared sessions; every file must have exactly those days (with --prices)")
    ap.add_argument("--out", help="existing folder that will receive one new run folder")
    ap.add_argument("--list", metavar="FOLDER", help="instead of running, list the complete saved runs directly inside FOLDER "
                    "with the best candidate, its net after fees and the difference from holding; reads only")
    ap.add_argument("--verify", metavar="RUN_FOLDER", help="instead of running, replay a saved run's panel and compare its seven "
                    "files and its dashboard's figures with the replay; uses RUN_FOLDER/panel/inputs.json when the run kept "
                    "one, otherwise add --panel with the original inputs.json; reads only")
    ap.add_argument("--name", help="exact name for the run folder (default: shared-run-DATE-TIME); refused if it exists")
    ap.add_argument("--open", action="store_true", help="open the dashboard in the default browser afterwards")
    a = ap.parse_args(argv)
    if a.verify is not None:
        if a.list or a.example or a.prices or a.out or a.name or a.open or a.start or a.end or a.synthetic or a.calendar:
            print("STOPPED: --verify RUN_FOLDER takes only --panel INPUTS_JSON beside it", file=sys.stderr)
            return 2
        from . import portfolio_verify
        result = portfolio_verify.verify(a.verify, a.panel)
        for line in portfolio_verify.render(result):
            print(line, file=sys.stdout if result["code"] != portfolio_verify.CANNOT else sys.stderr)
        return result["code"]
    if a.list:
        if a.panel or a.example or a.prices or a.out or a.name or a.open or a.start or a.end or a.synthetic or a.calendar:
            print("STOPPED: --list FOLDER is used on its own", file=sys.stderr)
            return 2
        from . import saved_runs
        found = saved_runs.scan(a.list)
        if found["problem"]:
            print("STOPPED: %s" % found["problem"], file=sys.stderr)
            return 2
        for line in saved_runs.listing(found):
            print(line)
        return 0
    if not a.out:
        print("STOPPED: give --out FOLDER, an existing folder that will receive the new run folder", file=sys.stderr)
        return 2
    if sum((bool(a.panel), bool(a.example), bool(a.prices))) != 1:
        print("STOPPED: give exactly one of --panel FILE, --example or --prices FOLDER", file=sys.stderr)
        return 2
    if not a.prices and (a.start or a.end or a.synthetic or a.calendar):
        print("STOPPED: --start, --end, --synthetic and --calendar belong to --prices FOLDER; a prepared panel "
              "already fixes them", file=sys.stderr)
        return 2
    try:
        if a.prices:
            folder = run_folder(a.prices, a.start or "", a.end or "", a.out, a.synthetic, a.calendar, a.name)
        else:
            folder = run(EXAMPLE_PANEL if a.example else a.panel, a.out, a.name)
    except RunProblem as e:
        print("STOPPED: %s" % e, file=sys.stderr)
        return 2
    for line in prepared_lines(folder) + summary_lines(folder):
        print(line)
    print("saved %s" % folder)
    print("dashboard %s" % os.path.join(folder, DASHBOARD))
    if a.open:
        try:
            open_dashboard(folder)
        except (OSError, webbrowser.Error) as error:
            print("The run was saved, but the browser did not open: %s" % error, file=sys.stderr)
    return 0

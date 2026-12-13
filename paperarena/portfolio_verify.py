"""Check a saved shared run against a fresh replay of its panel. Read-only.

    paperarena verify RUN_FOLDER
    paperarena verify RUN_FOLDER --panel ORIGINAL\\inputs.json

RUN_FOLDER is a folder written by paperarena portfolio. A run
made from a folder of daily CSVs kept its prepared inputs in RUN_FOLDER/panel,
and that copy is used unless --panel names another. A run made from a prepared
panel kept no copy, so the original inputs.json has to be given with --panel.

What is checked:
  1. The panel is replayed through the normal run logic (portfolio_run.replay,
     the same call a new run uses) for all four strategies.
  2. Each of the seven engine files (shared-portfolio.json, summary.csv,
     days.csv, positions.csv, requests.csv, fills.csv, report.md) must equal
     the replay byte for byte.
  3. The accounting data embedded in dashboard.html (cash, equity, daily P&L,
     positions, fills, fees, totals, drawdown, attribution, starting terms and
     warm-up closes) must equal the replay exactly, whatever unit the page
     stores it in. The page's title, source note, code, style and layout are
     not accounting data and are not part of the verdict.
  4. A dashboard saved by an earlier version may lack fields that were added
     later. What it holds is still compared exactly; the result then says
     LIMITED and names what the page does not hold, instead of claiming that
     those parts were checked.

Exit status:
  0  verified: the seven files and the dashboard's data equal the replay
  1  differs: at least one named file is missing, unreadable or different
  2  could not verify: bad usage, no panel, or the run or panel cannot be read
  3  limited: the seven files equal the replay and everything the dashboard
     holds equals it, but the dashboard lacks newer fields that were not checked
  4  wrong panel: the panel replays, but it is not the one the run records

Nothing is written, repaired, renamed or deleted, in the run folder, in the
panel or anywhere else. A replay shows that this panel, these rules and this
program give these files again. It cannot show that the prices are real.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

from . import portfolio_run
from .portfolio_run import DASHBOARD, ENGINE_FILES, KEPT_PANEL, RunProblem

VERIFIED, DIFFERS, CANNOT, LIMITED, WRONG_PANEL = 0, 1, 2, 3, 4
WORD = {VERIFIED: "VERIFIED", DIFFERS: "DIFFERS", CANNOT: "COULD NOT VERIFY", LIMITED: "VERIFIED, DASHBOARD LIMITED",
        WRONG_PANEL: "WRONG PANEL"}
COSMETIC = ("title", "local")                      # the page's heading text and its source note
_BLOCK = r'<script\b[^>]*\bid="%s"[^>]*>(.*?)</script>'
# What every dashboard has held since the first version. Anything else that is absent is an optional later field.
_CORE = frozenset((
    "models", "unit", "models.*", "models.*.days", "models.*.net", "models.*.gross", "models.*.fees",
    "models.*.days[].date", "models.*.days[].cash", "models.*.days[].equity", "models.*.days[].pnl",
    "models.*.days[].stocks", "models.*.days[].fills",
    "models.*.days[].stocks[].symbol", "models.*.days[].stocks[].shares", "models.*.days[].stocks[].close",
    "models.*.days[].stocks[].value", "models.*.days[].stocks[].pnl",
    "models.*.days[].fills[].symbol", "models.*.days[].fills[].shares", "models.*.days[].fills[].price",
    "models.*.days[].fills[].fee"))
_WORDS = {
    "config": "the record of starting cash, share cap and fee (config)",
    "warm": "the warm-up closes behind each signal (warm)",
    "cap": "the share cap beside the warm-up closes (cap)",
    "fee": "the order fee beside the warm-up closes (fee)",
    "models.*.days[].stocks[].open": "each stock's opening price, so the overnight and open-to-close split (open)",
    "models.*.days[].buying_cash": "the cash available after the opening sales (buying_cash)",
    "models.*.days[].fills[].session": "whether each fill was at the open or the close (session)",
    "models.*.episode": "the dates and amounts of the largest fall (episode)",
    "models.*.drawdown": "the largest percentage fall (drawdown)",
    "models.*.attribution": "the net result by stock (attribution)",
    "models.*.days[].stocks[].target": "each stock's signal (target)",
    "models.*.days[].stocks[].allocated": "the shares granted to each request (allocated)",
    "orders": "the orders table (orders)",
    "exact": "the exact-arithmetic flag (exact)",
}


class _Odd(Exception):
    """A value in the saved page is not something an exact comparison can read."""


def _read(path: str) -> Tuple[Optional[bytes], Optional[str]]:
    if not os.path.lexists(path):
        return None, "missing"
    try:
        with open(path, "rb") as f:
            return f.read(), None
    except OSError as e:
        return None, "unreadable (%s)" % (e.strerror or e)


def _first_difference(saved: bytes, fresh: bytes) -> str:
    if saved.replace(b"\r\n", b"\n") == fresh.replace(b"\r\n", b"\n"):
        return "only the line endings differ; every figure is the same, but the file is not the one the run wrote"
    a, b = saved.split(b"\n"), fresh.split(b"\n")
    for number, (x, y) in enumerate(zip(a, b), 1):
        if x != y:
            at = next((i for i, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y)))
            return "first difference at line %d, character %d: saved %s, replay %s" % (number, at + 1, _show(x, at), _show(y, at))
    if len(a) > len(b):
        return "the saved file has %d more line%s than the replay, from line %d" % (len(a) - len(b), "" if len(a) - len(b) == 1 else "s", len(b) + 1)
    return "the saved file stops early: the replay has %d more line%s after line %d" % (len(b) - len(a), "" if len(b) - len(a) == 1 else "s", len(a))


def _show(line: bytes, at: int = 0) -> str:
    """The part of a line around its first differing character, so a change far along a long line is still on show."""
    line = line.rstrip(b"\r")
    start = max(0, at - 40)
    piece = line[start:at + 41].decode("utf-8", "replace")
    return repr(("..." if start else "") + piece + ("..." if at + 41 < len(line) else ""))


# ------------------------------------------------------------------ dashboard
def _general(path: str) -> str:
    """models.sma5.days[3].stocks[0].open -> models.*.days[].stocks[].open"""
    path = re.sub(r"\[\d+\]", "[]", path)
    path = re.sub(r"^models\.[^.\[]+", "models.*", path)
    path = re.sub(r"^(models\.\*\.attribution|warm\.closes)\..+$", r"\1.*", path)
    return path


def _amount(value, unit: int) -> Fraction:
    if isinstance(value, bool):
        raise _Odd()
    if isinstance(value, int):
        return Fraction(value, unit)
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
        return Fraction(int(value), unit)
    raise _Odd()


class _Compare:
    def __init__(self, unit_saved: int, unit_fresh: int):
        self.us, self.uf = unit_saved, unit_fresh
        self.differences: List[str] = []
        self.absent: Dict[str, int] = {}
        self.checked = 0

    def differ(self, text: str) -> None:
        self.differences.append(text)

    def walk(self, saved, fresh, path: str, amount: bool) -> None:
        if isinstance(fresh, dict):
            if not isinstance(saved, dict):
                return self.differ("%s is not a table of values" % path)
            for key in fresh:
                where = "%s.%s" % (path, key) if path else key
                if not path and key in COSMETIC:
                    continue
                if key not in saved:
                    general = _general(where)
                    if general in _CORE or general in ("models.*.attribution.*", "warm.closes.*", "warm.dates", "warm.closes") \
                            or general.startswith(("config.", "models.*.episode.")):
                        self.differ("%s is missing" % where)
                    else:
                        self.absent[general] = self.absent.get(general, 0) + 1
                    continue
                self.walk(saved[key], fresh[key], where, self.is_amount(where, key, path))
            for key in saved:
                if key not in fresh and not (not path and key in COSMETIC):
                    self.differ("%s is not something the replay produces" % ("%s.%s" % (path, key) if path else key))
            return
        if isinstance(fresh, list):
            if not isinstance(saved, list):
                return self.differ("%s is not a list" % path)
            if len(saved) != len(fresh):
                return self.differ("%s has %d entr%s, the replay has %d" % (path, len(saved), "y" if len(saved) == 1 else "ies", len(fresh)))
            for index, (a, b) in enumerate(zip(saved, fresh)):
                self.walk(a, b, "%s[%d]" % (path, index), amount)
            return
        self.checked += 1
        if amount and fresh is not None:
            try:
                same = _amount(saved, self.us) == _amount(fresh, self.uf)
            except _Odd:
                return self.differ("%s is %r, which is not a whole number of the page's units" % (path, saved))
            if not same:
                a, b = _amount(saved, self.us), _amount(fresh, self.uf)
                self.differ("%s: saved %s, replay %s (%s)" % (path, _dollars(a), _dollars(b), _gap(a, b, max(self.us, self.uf))))
            return
        if type(saved) is not type(fresh) or saved != fresh:
            self.differ("%s: saved %s, replay %s" % (path, json.dumps(saved), json.dumps(fresh)))

    @staticmethod
    def is_amount(where: str, key: str, parent: str) -> bool:
        general = _general(where)
        if general.startswith("models.*"):
            return key in portfolio_run._AMOUNTS or general == "models.*.attribution.*"
        return general in ("fee", "config.start", "config.fee", "warm.closes.*")


def _dollars(value: Fraction) -> str:
    """Every digit of an amount whose denominator is a power of ten. Never rounded and never cut short."""
    sign = "-" if value < 0 else ""
    value = abs(value)
    whole, rest = divmod(value.numerator, value.denominator)
    digits = ""
    while rest:                                                  # ends: the page's unit is a power of ten
        rest *= 10
        digit, rest = divmod(rest, value.denominator)
        digits += str(digit)
    return "%s$%d.%s" % (sign, whole, digits.ljust(2, "0"))


def _gap(saved: Fraction, fresh: Fraction, unit: int) -> str:
    """The exact difference, counted in the finer of the two pages' units."""
    steps = (saved - fresh) * unit
    places = len(str(unit)) - 1
    return "saved is %s by exactly %d unit%s of the %s decimal place" % (
        "higher" if steps > 0 else "lower", abs(steps), "" if abs(steps) == 1 else "s",
        "%d%s" % (places, "th" if 10 <= places % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(places % 10, "th")))


def check_dashboard(saved: bytes, study: dict, heading: str = "Local shared run", sources: Optional[str] = None) -> dict:
    """Compare the page's embedded data with the replay's. {"state", "differences", "absent", "checked", "page"}"""
    out = {"state": "matches", "differences": [], "absent": [], "checked": 0, "page": ""}

    def stop(text):
        out["state"] = "differs"
        out["differences"] = [text]
        return out

    try:
        html = saved.decode("utf-8")
    except UnicodeDecodeError:
        return stop("the page is not UTF-8 text")
    blocks = re.findall(_BLOCK % "portfolioData", html, re.S)
    if len(blocks) != 1:
        return stop("the page holds %s embedded run data block%s (portfolioData); a run's dashboard holds one"
                    % (len(blocks) or "no", "" if len(blocks) == 1 else "s"))
    try:
        data = json.loads(blocks[0])
    except (ValueError, RecursionError) as e:
        return stop("the embedded run data cannot be read: %s" % e)
    if not isinstance(data, dict) or len(data) != 1 or not isinstance(next(iter(data.values())), dict):
        return stop("the embedded data does not hold exactly one run")
    page = next(iter(data.values()))
    if "unit" not in page:
        out["state"] = "limited"
        out["absent"] = ["the page's exact unit, so none of its figures could be read exactly; nothing in this dashboard was checked"]
        return out
    try:
        unit_saved = int(page["unit"]) if isinstance(page["unit"], str) and re.fullmatch(r"10*", page["unit"]) else 0
    except ValueError:
        unit_saved = 0
    if not unit_saved:
        return stop("unit is %r, not a power of ten" % (page["unit"],))
    compare = _Compare(unit_saved, int(study["unit"]))
    rest = {k: v for k, v in study.items() if k != "unit"}
    compare.walk({k: v for k, v in page.items() if k != "unit"}, rest, "", False)
    fees = re.findall(_BLOCK % "feeData", html, re.S)
    if fees:
        try:
            if len(fees) != 1 or json.loads(fees[0]) != {}:
                compare.differ("the page's archive fee table (feeData) is not empty; a run's dashboard has none")
        except ValueError:
            compare.differ("the page's archive fee table (feeData) cannot be read")
    out["checked"] = compare.checked
    out["differences"] = compare.differences
    out["absent"] = [_WORDS.get(key, key) for key in sorted(compare.absent)]
    out["state"] = "differs" if compare.differences else ("limited" if compare.absent else "matches")
    out["page"] = _page_note(html, study, heading, sources)
    return out


def _page_note(html: str, study: dict, heading: str, sources: Optional[str]) -> str:
    """How the page around the data compares with what this version writes. A note only, never part of the verdict."""
    try:
        fresh = portfolio_run.page_html(study, sources, heading=heading)
    except RunProblem:
        return "The page's code and layout were not compared (the dashboard sources are not beside this program)."

    def shell(text):
        text = re.sub(_BLOCK % "portfolioData", "", text, flags=re.S)
        return re.sub(r"<(title|h1)>.*?</\1>", "", text, flags=re.S)

    if html == fresh:
        return "The whole page is byte for byte what this version writes."
    if shell(html) == shell(fresh):
        return "The page's code and layout are this version's; only its title or source note differ, which is cosmetic."
    return ("The page's code, style or layout differ from this version's (an earlier or edited page). That is treated as "
            "cosmetic and was not checked; only the embedded figures were.")


# ---------------------------------------------------------------- the check
def _kept_receipt(folder: str) -> List[Tuple[str, str]]:
    """Files in RUN/panel that are no longer what panel/prepare.json recorded: [(relative name, reason)]."""
    base = os.path.join(folder, KEPT_PANEL)
    data, problem = _read(os.path.join(base, "prepare.json"))
    if data is None:
        return []                                             # no receipt: the panel's own digests still apply
    bad = []
    try:
        receipt = json.loads(data.decode("utf-8"))
        wanted = [("inputs.json", receipt["panel_list"]["sha256"])]
        wanted += [(s["tape"]["path"], s["tape"]["sha256"]) for s in receipt["stocks"]]
    except (ValueError, KeyError, TypeError):
        return [(KEPT_PANEL + "/prepare.json", "cannot be read as a preparation receipt")]
    for rel, digest in wanted:
        if not isinstance(rel, str) or os.path.isabs(rel) or ".." in rel.replace("\\", "/").split("/"):
            bad.append((KEPT_PANEL + "/prepare.json", "names a file outside the kept panel"))
            continue
        content, problem = _read(os.path.join(base, rel))
        name = KEPT_PANEL + "/" + rel.replace("\\", "/")
        if content is None:
            bad.append((name, problem))
        elif hashlib.sha256(content).hexdigest() != digest:
            bad.append((name, "is not the file panel/prepare.json recorded when the run was made"))
    return bad


def _recorded_inputs(saved: Optional[bytes]) -> Optional[list]:
    try:
        inputs = json.loads(saved.decode("utf-8"))["inputs"]
        return [(i["symbol"], i["file"], i["sha256"]) for i in inputs]
    except Exception:
        return None


def _how_to_pass_panel(folder: str, saved: Optional[bytes]) -> List[str]:
    lines = ["This run was made from a prepared panel, and a run folder does not keep a copy of a prepared panel "
             "(there is no %s inside it)." % os.path.join(KEPT_PANEL, "inputs.json"),
             "Give the inputs.json the run was made from:",
             "    paperarena verify \"%s\" --panel PATH\\TO\\inputs.json" % folder,
             "In the Saved runs window, press Verify and choose that inputs.json when asked."]
    recorded = _recorded_inputs(saved)
    if recorded:
        lines.append("shared-portfolio.json records the %d price file%s the panel must hold:" % (len(recorded), "" if len(recorded) == 1 else "s"))
        lines += ["    %s  %s  sha256 %s" % row for row in recorded[:40]]
        if len(recorded) > 40:
            lines.append("    and %d more" % (len(recorded) - 40))
    return lines


def needs_panel(run_folder: str) -> bool:
    """True when the run kept no panel, so the person has to point at the original inputs.json."""
    return not os.path.isfile(os.path.join(run_folder, KEPT_PANEL, "inputs.json"))


def verify(run_folder: str, panel: Optional[str] = None, sources: Optional[str] = None) -> dict:
    """Replay and compare. Returns {"code", "status", "run", "panel", "panel_source", "replayed", "files", "disagree",
    "lines"}; replayed is True only when the panel ran to the end for all four strategies.

    files is [(name, state, detail)] with state "matches", "differs", "missing", "unreadable", "limited" or
    "not checked"; disagree lists the names that are missing, unreadable or different. Only reads."""
    folder = os.path.abspath(os.path.expanduser(run_folder or ""))
    result = {"code": CANNOT, "status": WORD[CANNOT], "run": folder, "panel": None, "panel_source": None, "files": [],
              "disagree": [], "lines": [], "dashboard": None, "replayed": False}

    def finish(code, *lines):
        result["code"], result["status"] = code, WORD[code]
        result["lines"] = list(lines)
        return result

    if not run_folder or not os.path.isdir(folder):
        return finish(CANNOT, "%s is not a folder. Give the folder of one saved run." % (run_folder or "(nothing)"))
    saved = {}
    for name in ENGINE_FILES + (DASHBOARD,):
        saved[name] = _read(os.path.join(folder, name))
    if all(content is None for content, _ in saved.values()):
        return finish(CANNOT, "%s holds none of a saved run's files (%s). Give the folder of one saved run, not the folder "
                      "that contains several." % (folder, ", ".join(ENGINE_FILES + (DASHBOARD,))))
    kept_bad: List[Tuple[str, str]] = []
    if panel:
        panel_path = os.path.abspath(os.path.expanduser(panel))
        if os.path.isdir(panel_path):
            panel_path = os.path.join(panel_path, "inputs.json")
        source = "given"
        if not os.path.isfile(panel_path):
            return finish(CANNOT, "The panel %s is not a file. Give the inputs.json the run was made from." % panel)
    else:
        panel_path = os.path.join(folder, KEPT_PANEL, "inputs.json")
        source = "kept"
        if not os.path.isfile(panel_path):
            return finish(CANNOT, *_how_to_pass_panel(folder, saved["shared-portfolio.json"][0]))
        kept_bad = _kept_receipt(folder)
    result["panel"], result["panel_source"] = panel_path, source
    try:
        fresh, study, heading = portfolio_run.replay(panel_path, os.path.basename(folder))
    except RunProblem as e:
        if source == "kept":
            names = [name for name, _ in kept_bad] or [KEPT_PANEL + "/inputs.json"]
            result["disagree"] = names
            result["files"] = [(name, "differs", reason) for name, reason in kept_bad]
            return finish(DIFFERS, "The panel kept in the run folder can no longer be replayed: %s" % e,
                          *["%s %s." % pair for pair in kept_bad],
                          "The run's own inputs were changed or damaged, so its files could not be checked. If you still "
                          "have the original prepared inputs, pass them with --panel.")
        return finish(CANNOT, "The panel %s could not be replayed: %s" % (panel_path, e),
                      "Check that this is the inputs.json the run was made from and that its price files are unchanged.")
    except Exception as e:                                       # an odd panel must give a status, not a traceback
        return finish(CANNOT, "The panel %s could not be replayed: %s: %s" % (panel_path, type(e).__name__, e))
    result["replayed"] = True                                    # set only here: all four strategies ran to the end
    files, disagree = [], [name for name, _ in kept_bad]
    files += [(name, "differs", reason) for name, reason in kept_bad]
    for name in ENGINE_FILES:
        content, problem = saved[name]
        if content is None:
            files.append((name, "missing" if problem == "missing" else "unreadable", "" if problem == "missing" else problem))
            disagree.append(name)
        elif content == fresh[name].encode("utf-8"):
            files.append((name, "matches", ""))
        else:
            files.append((name, "differs", _first_difference(content, fresh[name].encode("utf-8"))))
            disagree.append(name)
    recorded, replayed = _recorded_inputs(saved["shared-portfolio.json"][0]), _recorded_inputs(fresh["shared-portfolio.json"].encode("utf-8"))
    wrong_panel = recorded is not None and recorded != replayed
    content, problem = saved[DASHBOARD]
    limited: List[str] = []
    if content is None:
        files.append((DASHBOARD, "missing" if problem == "missing" else "unreadable", "" if problem == "missing" else problem))
        disagree.append(DASHBOARD)
    else:
        page = check_dashboard(content, study, heading, sources)
        result["dashboard"] = page
        if page["state"] == "differs":
            shown = page["differences"][:6]
            more = len(page["differences"]) - len(shown)
            files.append((DASHBOARD, "differs", "embedded accounting data: " + "; ".join(shown) + ("; and %d more" % more if more > 0 else "")))
            disagree.append(DASHBOARD)
        elif page["state"] == "limited":
            limited = page["absent"]
            detail = ("%d embedded values matched the replay. Additional fields were not checked." % page["checked"]
                      if page["checked"] else "No embedded accounting values could be checked.")
            files.append((DASHBOARD, "limited", detail))
        else:
            files.append((DASHBOARD, "matches", "all %d embedded accounting values equal the replay" % page["checked"]))
    result["files"], result["disagree"] = files, disagree
    lines = []
    if wrong_panel and source == "given":
        theirs, ours = {s: (f, h) for s, f, h in recorded}, {s: (f, h) for s, f, h in replayed}
        notes = []
        only_run, only_panel = sorted(set(theirs) - set(ours)), sorted(set(ours) - set(theirs))
        changed = sorted(s for s in set(theirs) & set(ours) if theirs[s][1] != ours[s][1])
        if only_run:
            notes.append("the run has %s, which this panel lacks" % ", ".join(only_run[:12]))
        if only_panel:
            notes.append("this panel has %s, which the run lacks" % ", ".join(only_panel[:12]))
        if changed:
            notes.append("the price file differs for %s" % ", ".join(changed[:12]))
        if not notes:
            notes.append("the same stocks and files are listed differently")
        result["files"], result["disagree"] = [], []            # against another panel, a difference says nothing
        return finish(WRONG_PANEL, "This panel is not the one the run records: %s." % "; ".join(notes),
                      "shared-portfolio.json lists the price files a run used, with their SHA-256. Either %s is not the "
                      "inputs.json this run was made from, or the saved shared-portfolio.json was changed." % panel_path,
                      "Nothing can be said about the saved files until the original panel is given with --panel.")
    if disagree:
        lines.append("%d file%s disagree%s with the replay: %s." % (len(disagree), "" if len(disagree) == 1 else "s",
                                                                 "s" if len(disagree) == 1 else "", ", ".join(disagree)))
        lines.append("Do not rely on the named files. Nothing was repaired. To get a clean copy, run the panel again into "
                     "a new folder; the saved run is left exactly as it is.")
        if set(disagree) == {DASHBOARD}:
            lines.append("The seven ledger and report files equal the replay; only the dashboard's figures do not.")
        return finish(DIFFERS, *lines)
    if limited:
        if not result["dashboard"]["checked"]:
            return finish(LIMITED, "The seven ledger and report files equal the replay byte for byte.",
                          "The page lacks %s." % "; ".join(limited))
        return finish(LIMITED, "The seven ledger and report files equal the replay byte for byte.",
                      "The available dashboard figures match. The following fields were not checked because the page "
                      "does not hold them: %s." % "; ".join(limited),
                      "To get a dashboard with every current field, run the panel again into a new folder.")
    return finish(VERIFIED, "The seven ledger and report files equal the replay byte for byte, and the dashboard's "
                  "embedded accounting data equals it exactly.")


def render(result: dict) -> List[str]:
    """Plain lines for the command line or a window."""
    lines = ["Verify saved run %s" % result["run"]]
    if result["panel"]:
        lines.append("Panel %s (%s)" % (result["panel"], "kept in the run folder" if result["panel_source"] == "kept"
                                        else "given"))
        if result.get("replayed"):
            lines.append("Replayed all four strategies from the panel. Nothing was written.")
        else:
            lines.append("The replay did not complete, so no strategy was replayed and no saved file was compared. "
                         "Nothing was written.")
    width = max([len(name) for name, _, _ in result["files"]] or [0])
    for name, state, detail in result["files"]:
        lines.append("  %-11s %-*s %s" % (state.upper(), width, name, detail))
    page = result.get("dashboard")
    if page and page.get("page"):
        lines.append("  " + page["page"])
    lines.append("RESULT: %s" % result["status"])
    lines += result["lines"]
    return lines


def short(result: dict) -> str:
    """A few sentences for a small window."""
    name = os.path.basename(result["run"])
    if result["code"] == VERIFIED:
        return "%s is verified. %s Nothing was changed." % (name, " ".join(result["lines"]))
    if result["code"] == LIMITED:
        return "%s: ledgers verified, dashboard only partly checkable. %s Nothing was changed." % (name, " ".join(result["lines"]))
    if result["code"] == DIFFERS:
        details = ["%s (%s)" % (n, d if d else s) for n, s, d in result["files"] if s not in ("matches", "limited")]
        return "%s does NOT match its replay. %s %s Nothing was changed." % (name, " ".join(result["lines"][:1]), " ".join(details)[:900])
    if result["code"] == WRONG_PANEL:
        return "%s could not be verified with that panel. %s Nothing was changed." % (name, " ".join(result["lines"]))
    return "%s could not be verified. %s Nothing was changed." % (name, " ".join(result["lines"][:2]))


class Verifier:
    """One verification at a time for a window; the replay runs on another thread."""

    def __init__(self, work=verify):
        self._work, self._busy, self._guard = work, False, threading.Lock()

    @property
    def busy(self) -> bool:
        return self._busy

    def start(self, run_folder: str, panel: Optional[str], done) -> bool:
        """Begin on another thread; done(result) is called from it. False if one is already running."""
        with self._guard:
            if self._busy:
                return False
            self._busy = True

        def body():
            try:
                result = self._work(run_folder, panel)
            except Exception as e:                               # never let a window wait for ever
                result = {"code": CANNOT, "status": WORD[CANNOT], "run": os.path.abspath(run_folder), "panel": panel,
                          "panel_source": None, "files": [], "disagree": [], "dashboard": None, "replayed": False,
                          "lines": ["unexpected error, nothing was changed: %s: %s" % (type(e).__name__, e)]}
            finally:
                with self._guard:
                    self._busy = False
            done(result)

        threading.Thread(target=body, daemon=True).start()
        return True

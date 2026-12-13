"""Two saved shared runs side by side, read only.

compare(folder_a, folder_b) reads each run's shared-portfolio.json and
summary.csv, checks the net and fees against fills.csv, and sets the four
strategies beside each other: net profit after fees, fees paid, and net less that
same run's buy and hold. Each run keeps its own figures; nothing is added,
averaged or subtracted across the two runs.

The report's used_rows_sha256 covers exactly the warm-up and scored rows the
simulator read (symbol, date, open, close, with prices in one canonical
spelling). Two runs with the same value used the same prices; different values
mean different histories, even when every result is equal. A report without a
well-formed value is "unknown", and so is any comparison that involves it.

Exact Decimal arithmetic throughout; amounts are shown with every digit kept.
Nothing is written, repaired or renamed, and nothing goes online.

    python -m paperarena.saved_compare RUN_FOLDER_A RUN_FOLDER_B
"""
from __future__ import annotations

import csv
import os
import sys
from decimal import Decimal, DecimalException, Inexact
from typing import List, Optional

from . import saved_runs
from .saved_runs import BENCHMARK, CANDIDATES, NotARun, money
from .shared_portfolio import exact_money

ORDER = (BENCHMARK,) + CANDIDATES
FRIENDLY = {"buy_and_hold": "Buy and hold", "momentum1": "One-day momentum", "sma5": "Five-close average",
            "breakout10": "Ten-close breakout"}
UNKNOWN = "unknown"
SAME, DIFFERENT = "same", "different"


def fingerprint(value) -> Optional[str]:
    """The report's used-rows fingerprint in lower case, or None when it is absent or not a SHA-256."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if len(text) != 64 or any(c not in "0123456789abcdef" for c in text):
        return None
    return text


def _fill_totals(folder: str) -> dict:
    totals = {name: [Decimal(0), Decimal(0)] for name in ORDER}
    try:
        with open(os.path.join(folder, "fills.csv"), newline="", encoding="utf-8") as stream:
            fills = csv.DictReader(stream)
            if not {"strategy", "side", "price", "qty", "fee"} <= set(fills.fieldnames or ()):
                raise NotARun("fills.csv is missing the columns needed to check fees and net P&L")
            for row in fills:
                account = totals[row["strategy"]]
                price, fee = Decimal(row["price"]), Decimal(row["fee"])
                qty = int(row["qty"])
                if not (price.is_finite() and fee.is_finite() and price > 0 and fee >= 0 and qty > 0):
                    raise ValueError("invalid price, quantity or fee")
                if row["side"] not in ("buy", "sell"):
                    raise ValueError("unknown order side")
                account[0] += price * (qty if row["side"] == "sell" else -qty) - fee
                account[1] += fee
    except (OSError, ValueError, KeyError, TypeError, csv.Error, DecimalException) as exc:
        raise NotARun("cannot reconcile fills.csv: %s" % exc) from exc
    return totals


def load(folder: str, *, dashboard_file=None) -> dict:
    """Read both summaries once and reconcile the comparison's net and fees to filled orders."""
    base, doc, csv_rows = saved_runs.read_summary(folder, dashboard_file=dashboard_file)
    summaries = {row["strategy"]: row for row in csv_rows}
    table = {}
    try:
        with exact_money():
            filled = _fill_totals(folder)
            for row in doc["summary"]:
                name = row["strategy"]
                net = base["nets"][name]
                fees = saved_runs._amount(row, "fees", name)
                start = saved_runs._amount(row, "starting_cash", name)
                for field, value in (("fees", fees), ("starting_cash", start)):
                    if Decimal(summaries[name].get(field) or "NaN") != value:
                        raise NotARun("summary.csv and shared-portfolio.json disagree about %s for %s" % (field, name))
                if filled[name] != [net, fees]:
                    raise NotARun("fills.csv and the saved summaries disagree about net P&L or fees for %s" % name)
                table[name] = {"net": net, "fees": fees, "starting_cash": start, "against_holding": net - base["holding_net"]}
    except Inexact:
        raise NotARun("an amount in shared-portfolio.json is too long to be read exactly")
    starts = [table[name]["starting_cash"] for name in ORDER]
    sessions = doc.get("sessions") if isinstance(doc.get("sessions"), dict) else {}
    warm = (sessions.get("warmup_first"), sessions.get("warmup_last"))
    side = {
        "name": base["name"], "folder": base["folder"], "source": base["source"], "first": base["first"], "last": base["last"],
        "warmup": warm if all(saved_runs._is_date(d) for d in warm) else None,
        "stocks": base["stocks"], "symbols": list(doc["symbols"]),
        "starting_cash": starts[0] if all(s == starts[0] for s in starts) else None,
        "fingerprint": fingerprint(doc.get("used_rows_sha256")), "strategies": table, "listed": base,
    }
    if dashboard_file is not None:
        side["dashboard_file"] = os.path.abspath(dashboard_file)
    return side


def history(a: dict, b: dict) -> str:
    """SAME, DIFFERENT or UNKNOWN for the prices the two runs actually used."""
    if a["fingerprint"] is None or b["fingerprint"] is None:
        return UNKNOWN
    return SAME if a["fingerprint"] == b["fingerprint"] else DIFFERENT


def compare(folder_a: str, folder_b: str) -> dict:
    """{"a", "b", "history", "same_folder"}; NotARun (with .which = "a" or "b") if either is not a readable run."""
    sides = []
    for which, folder in (("a", folder_a), ("b", folder_b)):
        try:
            sides.append(load(folder))
        except NotARun as e:
            e.which = which
            raise
    a, b = sides
    return {"a": a, "b": b, "history": history(a, b),
            "same_folder": os.path.normcase(os.path.realpath(a["folder"])) == os.path.normcase(os.path.realpath(b["folder"]))}


def unchanged(side: dict) -> Optional[dict]:
    """The run re-read now if it still says exactly what the comparison shows; raises NotARun if it cannot be read,
    returns None if it reads but differs."""
    now = load(side["folder"], dashboard_file=side.get("dashboard_file"))
    return now if now == side else None


# ------------------------------------------------------------------ words
def capital_text(side: dict) -> str:
    if side["starting_cash"] is None:
        return "differs by strategy: " + ", ".join(
            "%s %s" % (FRIENDLY[n], money(side["strategies"][n]["starting_cash"])) for n in ORDER)
    return "%s for each strategy" % money(side["starting_cash"])


def fingerprint_text(side: dict) -> str:
    return side["fingerprint"] or UNKNOWN


def against_text(side: dict, name: str) -> str:
    if name == BENCHMARK:
        return "the benchmark"
    gap = side["strategies"][name]["against_holding"]
    if gap == 0:
        return "$0.00 (level)"
    return "%s (%s)" % (money(gap, True), "ahead" if gap > 0 else "behind")


def net_text(side: dict, name: str) -> str:
    net = side["strategies"][name]["net"]
    return "%s (%s)" % (money(net, True), "profit" if net > 0 else ("loss" if net < 0 else "break-even"))


def side_lines(letter: str, side: dict) -> List[str]:
    """The identifying lines for one run."""
    warm = "warm-up %s to %s" % side["warmup"] if side["warmup"] else "warm-up dates unknown"
    stocks = "%d stock%s (%s)" % (side["stocks"], "" if side["stocks"] == 1 else "s", ", ".join(side["symbols"][:12])
                                  + (", …" if len(side["symbols"]) > 12 else ""))
    return ["Run %s: %s (from a %s)" % (letter, side["name"], side["source"]),
            "  Scored %s to %s; %s" % (side["first"], side["last"], warm),
            "  %s; starting capital %s" % (stocks, capital_text(side)),
            "  Price fingerprint: %s" % fingerprint_text(side)]


def history_text(result: dict) -> str:
    a, b = result["a"], result["b"]
    if result["same_folder"]:
        return "Both sides are the same saved run."
    if result["history"] == UNKNOWN:
        missing = [letter for letter, side in (("A", a), ("B", b)) if side["fingerprint"] is None]
        return ("Price history: unknown. Run %s has no price fingerprint in its report, so it cannot be told whether the two "
                "runs used the same prices." % " and run ".join(missing))
    if result["history"] == SAME:
        return ("Price history: the same. Both runs read exactly the same warm-up and scored opens and closes for the same "
                "stocks (matching fingerprints), however the numbers were written in the input files.")
    same_results = all(a["strategies"][n]["net"] == b["strategies"][n]["net"] and a["strategies"][n]["fees"] == b["strategies"][n]["fees"]
                       for n in ORDER)
    tail = (" The results happen to be equal, but they come from different prices." if same_results else "")
    return ("Price history: different. At least one stock, date, warm-up price or scored price differs between the two runs "
            "(the fingerprints do not match), so read each run on its own." + tail)


def cells(result: dict, name: str) -> tuple:
    """One table row: strategy, then net, fees and against-own-holding for run A, then the same for run B."""
    row = [FRIENDLY[name]]
    for key in ("a", "b"):
        side = result[key]
        row += [net_text(side, name), money(side["strategies"][name]["fees"]), against_text(side, name)]
    return tuple(row)


HEADINGS = ("Strategy", "A: profit after fees", "A: fees", "A: against its own holding",
            "B: profit after fees", "B: fees", "B: against its own holding")
NOTE = ("Each run's figures are its own. \"Against its own holding\" is that strategy's net less buy and hold in the same run; "
        "nothing is subtracted between run A and run B.")


def lines(result: dict) -> List[str]:
    """Plain text for the command line."""
    out = side_lines("A", result["a"]) + side_lines("B", result["b"]) + [history_text(result), ""]
    for name in ORDER:
        out.append(FRIENDLY[name])
        for letter, key in (("A", "a"), ("B", "b")):
            side = result[key]
            out.append("  %s: net %s; fees %s; against its own holding: %s" % (
                letter, net_text(side, name), money(side["strategies"][name]["fees"]), against_text(side, name)))
    return out + ["", NOTE]


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0].startswith("-"):
        print("usage: python -m paperarena.saved_compare RUN_FOLDER_A RUN_FOLDER_B", file=sys.stderr)
        return 2
    try:
        result = compare(args[0], args[1])
    except NotARun as e:
        folder = args[0] if getattr(e, "which", "a") == "a" else args[1]
        print("%s is not a complete saved run: %s" % (folder, e), file=sys.stderr)
        return 1
    print("\n".join(lines(result)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

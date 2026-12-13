"""Write a plan before looking at prices, and check a finished run against it.

    python -m paperarena.plan new --symbols ALPHA BETA --start 2031-03-20 --end 2031-03-31
        --candidate momentum1 --question "Did momentum1 beat buy and hold after fees?" --out my-plan.json
    paperarena prepare my-prices --plan my-plan.json --out my-panel
    python -m paperarena.panel my-panel\\inputs.json --out my-run
    python -m paperarena.plan check my-plan.json --digest THE-DIGEST-YOU-KEPT
        --panel my-panel\\inputs.json --run my-run

Optional and offline. "new" takes no price folder: it opens no price file, runs
no backtest and reads no result. It writes the plan, a small file holding the
plan's SHA-256 digest, and prints the digest so a copy can be kept somewhere
else. "check" compares the plan file with the digest that was kept, verifies the
saved run with verify_run's checks, requires the run to be the planned sample,
and only then reports the plan's one primary statistic from the saved reports.

What this is not: a local file and a local clock are not a trusted timestamp
service. The plan's creation time is whatever this computer's clock said, and
nothing here shows that nobody had seen the prices. A copy of the digest kept
apart from the plan before the run shows only that the plan checked later is
the same file as the one that digest was taken from. Nothing is uploaded and no
third party is contacted.

The arena itself is not changed: the plan records the arena-1 entrants, starting
cash, share cap, fee, timing and benchmark as they are, and the user chooses
only the symbols, the scored dates, the question and which existing candidate is
the primary one. Standard library only.
"""
import argparse
import json
import os
import sys
from decimal import Decimal
from fractions import Fraction
from typing import Dict, List, Optional

from . import arena, verify
from .planfile import (BENCHMARK, CANDIDATES, PARAMETERS, PERIOD, PLAN_LIMITS, RULES_VERSION, SCHEMA, STATISTIC,  # noqa: F401
                       TIMING, PlanProblem, _key, _n, _sha, check_choices, clean_digest, describe, local_now,
                       new_plan, parse_plan, plan_bytes, read_plan, sample_problems)

RESULT_SCHEMA = "paperarena.plan.result/1"
RESULT_NAMES = ("plan-result.json", "plan-result.md")


def _money(x) -> str:
    """Exact two-decimal dollars for a Decimal, or for a Fraction rounded half-even."""
    if isinstance(x, Fraction):
        x = Decimal(round(x * 100)) / Decimal(100)        # round() on a Fraction is exact, half-even
    q = x.quantize(Decimal("0.01"))
    if q == 0:
        q = Decimal("0.00")
    return format(q, "f")


def _signed(x) -> str:
    text = _money(x)
    return text if text.startswith("-") or Decimal(text) == 0 else "+" + text


# ------------------------------------------------------------------ checking a finished run
class Check:
    def __init__(self):
        self.lines: List[str] = []
        self.failed = False
        self.verified: List[str] = []

    def ok(self, line: str, evidence: Optional[str] = None):
        self.lines.append("ok: " + line)
        if evidence:
            self.verified.append(evidence)

    def bad(self, line: str):
        self.lines.append("PROBLEM: " + line)
        self.failed = True

    def more(self, line: str):
        self.lines.append("   " + line)


def _load_json(path: str):
    try:
        with open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def _entry(board: list, entrant: str) -> Optional[dict]:
    for row in board if isinstance(board, list) else []:
        if isinstance(row, dict) and row.get("id") == entrant:
            return row
    return None


def check(plan_path: str, retained: str, panel_list: str, run_dir: str) -> dict:
    """Compare everything and return {"check": Check, "result": dict or None}. Reads only."""
    chk = Check()
    retained = clean_digest(retained)
    data, doc = read_plan(plan_path)
    digest = _sha(data)
    out = {"check": chk, "result": None, "plan": doc, "plan_sha256": digest}
    # 1. the plan against the digest that was kept
    if digest != retained:
        chk.bad("the plan file is not the one the retained digest was taken from")
        chk.more("retained digest   %s" % retained)
        chk.more("this plan file    %s" % digest)
        chk.more("The plan was changed, or this is a different plan. Nothing else was compared.")
        return out
    chk.ok("the plan file's SHA-256 equals the retained digest %s" % retained,
           "the plan file checked now is byte for byte the file the retained digest %s was taken from" % retained)
    # 2. the saved run itself
    rep = verify.verify(panel_list, run_dir)
    code = rep.exit_code()
    if code != verify.VERIFIED:
        chk.bad("the saved run did not pass verification, so no result is reported from it")
        chk.more(verify.VERDICTS[code])
        chk.more("Run python -m paperarena.verify on the same panel list and run folder for the details.")
        return out
    chk.ok("the saved run verified: receipt, saved files, inputs and money replayed from the tapes",
           "the saved match reports are the ones this engine reproduces from the tapes the panel list names")
    run = _load_json(os.path.join(run_dir, "run.json"))
    matches = run["matches"]
    # 3. the preparation receipt, when there is one beside the panel list
    receipt_path = os.path.join(os.path.dirname(os.path.abspath(panel_list)), "prepare.json")
    receipt = _load_json(receipt_path) if os.path.isfile(receipt_path) else None
    noted = None
    if isinstance(receipt, dict) and isinstance(receipt.get("plan"), dict):
        same_list = receipt.get("panel_list", {}).get("sha256") == run.get("panel_list", {}).get("sha256")
        if receipt["plan"].get("sha256") != digest:
            chk.bad("prepare.json beside the panel list says the bundle was prepared from a different plan (%s)"
                    % receipt["plan"].get("sha256"))
        elif not same_list:
            chk.bad("prepare.json beside the panel list names this plan but describes a different panel list")
        else:
            chk.ok("prepare.json beside the panel list records this plan's digest and this panel list",
                   "the preparation receipt beside the panel list names the same plan digest (the receipt is the "
                   "user's own file and is not itself protected)")
    else:
        noted = ("no preparation receipt naming a plan is beside the panel list, so how the bundle was prepared "
                 "was not checked; the saved reports were compared with the plan directly")
    # 4. the sample
    by_symbol: Dict[str, List[dict]] = {}
    for m in matches:
        by_symbol.setdefault(m.get("symbol"), []).append(m)
    problems = sample_problems(doc, [s for s in by_symbol if isinstance(s, str)], "the run")
    if problems:
        chk.bad(problems[0])
        for line in problems[1:]:
            chk.more(line.strip())
    repeated = sorted((s for s, ms in by_symbol.items() if len(ms) > 1), key=_key)
    if repeated:
        chk.bad("the plan is one scored period per stock, but the run has more than one match for: %s"
                % ", ".join(repeated))
    if not problems and not repeated:
        chk.ok("the run's stocks are exactly the planned %s, one match each: %s"
               % (_n(len(doc["symbols"]), "stock"), ", ".join(doc["symbols"])))
    # 5. dates, entrants, costs and rules, from each saved report
    p = doc["parameters"]
    cand, bench = doc["primary_candidate"], doc["benchmark"]
    reports: Dict[str, dict] = {}
    date_bad, other_bad = [], []
    if run.get("rules_version") != doc["rules_version"]:
        other_bad.append("the run's rules are %s, the plan's are %s" % (run.get("rules_version"), doc["rules_version"]))
    for m in sorted(matches, key=lambda m: _key(str(m.get("symbol")))):
        label = "%s" % m.get("symbol")
        report = _load_json(os.path.join(run_dir, *str(m.get("report")).split("/")))
        if not isinstance(report, dict):
            other_bad.append("%s: the saved report cannot be read" % label)
            continue
        man = report.get("manifest", {})
        bounds, params = man.get("date_bounds", {}), man.get("parameters", {})
        first, last = bounds.get("evaluation_first_session"), bounds.get("evaluation_last_session")
        if first != doc["scored_start"] or bounds.get("holdout_start") != doc["scored_start"]:
            date_bad.append("%s: scored from %s, planned start %s" % (label, first, doc["scored_start"]))
        if last != doc["scored_end"]:
            date_bad.append("%s: scored to %s, planned end %s" % (label, last, doc["scored_end"]))
        if man.get("rules_version") != doc["rules_version"]:
            other_bad.append("%s: rules %s, planned %s" % (label, man.get("rules_version"), doc["rules_version"]))
        for key, word in (("fee_per_filled_order", "fee"), ("initial_cash", "starting cash"),
                          ("share_cap_per_trade", "share cap"), ("warmup_sessions", "warm-up sessions")):
            if str(params.get(key)) != str(p[key]) or Decimal(str(params.get(key))) != Decimal(str(p[key])):
                other_bad.append("%s: %s %s, planned %s" % (label, word, params.get(key), p[key]))
        board = report.get("leaderboard")
        c_row, b_row = _entry(board, cand), _entry(board, bench)
        if c_row is None or c_row.get("role") != "candidate":
            other_bad.append("%s: the planned primary candidate %s is not a candidate in the saved report" % (label, cand))
        if b_row is None or b_row.get("role") != "benchmark":
            other_bad.append("%s: the planned benchmark %s is not the benchmark in the saved report" % (label, bench))
        ids = sorted(r.get("id") for r in board) if isinstance(board, list) else []
        if ids != sorted(arena.ORDER):
            other_bad.append("%s: the saved report's entrants are %s, not the unchanged arena's %s"
                             % (label, ", ".join(map(str, ids)), ", ".join(sorted(arena.ORDER))))
        reports[m.get("symbol")] = report
    if date_bad:
        chk.bad("the run's scored dates are not the planned %s to %s" % (doc["scored_start"], doc["scored_end"]))
        for line in date_bad:
            chk.more(line)
    else:
        chk.ok("every saved report is scored from %s to %s, as planned" % (doc["scored_start"], doc["scored_end"]))
    if other_bad:
        chk.bad("the run's entrants, costs or rules are not the planned ones")
        for line in other_bad:
            chk.more(line)
    else:
        chk.ok("primary candidate %s, benchmark %s, $%s fee, $%s starting cash, %d-share cap and rules %s agree "
               "in every saved report" % (cand, bench, p["fee_per_filled_order"], p["initial_cash"],
                                          p["share_cap_per_trade"], doc["rules_version"]))
    if chk.failed:
        return out
    chk.verified.append("the saved reports' stocks, scored start and end dates, primary candidate, benchmark, fee, "
                        "starting cash, share cap and rules agree with the plan")
    out["noted"] = noted
    out["result"] = compute(doc, digest, reports, run)
    return out


def compute(doc: dict, digest: str, reports: Dict[str, dict], run: dict) -> dict:
    """The plan's statistic, from the saved verified reports only. Exact arithmetic."""
    bench = doc["benchmark"]
    n = len(doc["symbols"])
    per_candidate = {}
    for cand in CANDIDATES:
        rows, total, wins, ties, losses = [], Decimal(0), 0, 0, 0
        for symbol in doc["symbols"]:
            board = reports[symbol]["leaderboard"]
            c, b = Decimal(_entry(board, cand)["net_profit"]), Decimal(_entry(board, bench)["net_profit"])
            diff = c - b
            total += diff
            wins += diff > 0
            ties += diff == 0
            losses += diff < 0
            rows.append({"symbol": symbol, "candidate_net": _money(c), "benchmark_net": _money(b),
                         "difference": _money(diff),
                         "outcome": "win" if diff > 0 else "loss" if diff < 0 else "tie"})
        mean = Fraction(total) / n
        per_candidate[cand] = {"matches": n, "sum_difference": _money(total),
                               "mean_difference_exact": "%d/%d" % (mean.numerator, mean.denominator),
                               "mean_difference": _money(mean), "wins": wins, "ties": ties, "losses": losses,
                               "per_stock": rows}
    p = doc["parameters"]
    return {
        "schema": RESULT_SCHEMA,
        "plan_sha256": digest,
        "question": doc["question"],
        "primary_candidate": doc["primary_candidate"], "benchmark": bench,
        "primary_statistic": STATISTIC,
        "primary": per_candidate[doc["primary_candidate"]],
        "secondary": {c: per_candidate[c] for c in doc["other_candidates_kept_as_secondary"]},
        "scored_start": doc["scored_start"], "actual_end": doc["scored_end"],
        "timing": TIMING,
        "costs": {"fee_per_filled_order": p["fee_per_filled_order"], "initial_cash": p["initial_cash"],
                  "share_cap_per_trade": p["share_cap_per_trade"]},
        "rules_version": doc["rules_version"], "engine_version": run.get("engine_version"),
        "panel_list_sha256": run.get("panel_list", {}).get("sha256"),
        "declared_synthetic": bool(run.get("panel_list", {}).get("declared_synthetic")),
    }


NOT_VERIFIED = [
    "when the plan was written: its creation time is this computer's own clock, not a trusted timestamp",
    "that nobody had seen these prices, or any result, before the plan was written",
    "that the retained digest was really kept before the run: only you know where and when you kept it",
    "that the prices are real, accurate or were tradable, and anything about future returns",
]


def render(found: dict, plan_path: str, panel_list: str, run_dir: str) -> str:
    chk, res, doc = found["check"], found["result"], found["plan"]
    L = ["PaperArena plan check (rules %s). Read-only." % arena.RULES_VERSION,
         "plan:       %s" % os.path.abspath(plan_path), "panel list: %s" % os.path.abspath(panel_list),
         "run folder: %s" % os.path.abspath(run_dir), ""]
    L += chk.lines
    L.append("")
    if res is None:
        L += ["NOT VERIFIED AGAINST THE PLAN. This comparison is not complete and no result is reported for it.",
              "Exit status 1."]
        return "\n".join(L) + "\n"
    pr = res["primary"]
    n = pr["matches"]
    L += ["Question: %s" % res["question"],
          "Historical paper result%s. Scored %s to %s (actual end date %s)." % (
              " on prices the panel declares as made up" if res["declared_synthetic"] else "",
              res["scored_start"], res["actual_end"], res["actual_end"]),
          "Timing: %s" % res["timing"],
          "Costs: $%s per filled order; each entrant starts each match with $%s and trades at most %d shares at a time."
          % (res["costs"]["fee_per_filled_order"], res["costs"]["initial_cash"], res["costs"]["share_cap_per_trade"]),
          "",
          "Primary statistic: equal-weight mean after-fee difference per match, %s minus %s"
          % (res["primary_candidate"], res["benchmark"]),
          "  value        %s dollars per match (exactly %s)" % (_signed(Decimal(pr["mean_difference"])),
                                                                 pr["mean_difference_exact"]),
          "  denominator  %s (one per planned stock); sum of differences %s" % (
              _n(n, "match", "matches"), _signed(Decimal(pr["sum_difference"]))),
          "  strict wins / ties / losses   %d / %d / %d" % (pr["wins"], pr["ties"], pr["losses"]),
          "",
          "%-10s %14s %14s %12s  %s" % ("stock", res["primary_candidate"] + " net", res["benchmark"] + " net",
                                        "difference", "outcome")]
    for row in pr["per_stock"]:
        L.append("%-10s %14s %14s %12s  %s" % (row["symbol"], row["candidate_net"], row["benchmark_net"],
                                               _signed(Decimal(row["difference"])), row["outcome"]))
    if res["secondary"]:
        L += ["", "Other candidates, kept as planned (secondary, not the plan's statistic):"]
        for c, s in res["secondary"].items():
            L.append("  %-12s mean %s per match, %d / %d / %d wins / ties / losses" % (
                c, _signed(Decimal(s["mean_difference"])), s["wins"], s["ties"], s["losses"]))
    L += ["", "Verified:"] + ["  - " + v for v in chk.verified]
    if found.get("noted"):
        L += ["Not checked:", "  - " + found["noted"]]
    L += ["Not verified, and not claimed:"] + ["  - " + v for v in NOT_VERIFIED]
    L += ["", "MATCHES THE PLAN. This describes one historical period and says nothing about future profit.",
          "Exit status 0."]
    return "\n".join(L) + "\n"


def save_result(found: dict, text: str, folder: str) -> None:
    folder = os.path.abspath(folder)
    if os.path.lexists(folder) and not os.path.isdir(folder):
        raise PlanProblem("--save %s exists and is not a folder" % folder)
    present = [n for n in RESULT_NAMES if os.path.lexists(os.path.join(folder, n))]
    if present:
        raise PlanProblem("--save %s already holds %s; nothing was replaced" % (folder, ", ".join(present)))
    doc = dict(found["result"])
    doc["verified"] = found["check"].verified
    doc["not_checked"] = [found["noted"]] if found.get("noted") else []
    doc["not_verified"] = NOT_VERIFIED
    body = [line for line in text.split("\n")
            if not line.startswith(("plan:  ", "panel list: ", "run folder: "))]      # no paths in the saved copy
    try:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, RESULT_NAMES[0]), "xb") as f:
            f.write((json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii"))
        with open(os.path.join(folder, RESULT_NAMES[1]), "xb") as f:
            f.write(("# Plan check\n\n```\n" + "\n".join(body).rstrip("\n") + "\n```\n").encode("utf-8"))
    except OSError as exc:
        raise PlanProblem("could not save the result: %s" % exc)


# ------------------------------------------------------------------ command line
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m paperarena.plan",
        description="Write a plan before looking at prices (new), and check a finished run against it (check). "
                    "Offline. Not a trusted timestamp.",
        epilog="Exit status: 0 done; 1 refused or not matching the plan; 2 bad usage.")
    sub = ap.add_subparsers(dest="command")
    new = sub.add_parser("new", help="write a plan; takes no price folder and opens no price file",
                         description="Write a plan and print its digest. No price file is opened.")
    new.add_argument("--symbols", nargs="+", required=True, metavar="SYMBOL",
                     help="the stocks, by price file name without .csv, in any order")
    new.add_argument("--start", required=True, metavar="YYYY-MM-DD", help="first scored session")
    new.add_argument("--end", required=True, metavar="YYYY-MM-DD", help="last scored session")
    new.add_argument("--candidate", required=True, choices=CANDIDATES, help="the primary candidate")
    new.add_argument("--question", required=True, metavar="TEXT", help="the question, in plain words (one line)")
    new.add_argument("--out", required=True, metavar="NEW_FILE", help="where to write the plan (a new .json file)")
    chk = sub.add_parser("check", help="check a finished run against a plan and the digest you kept",
                         description="Compare a plan with its retained digest and with a saved, verified run.")
    chk.add_argument("plan", help="the plan file")
    group = chk.add_mutually_exclusive_group(required=True)
    group.add_argument("--digest", metavar="HEX", help="the digest you kept when the plan was written")
    group.add_argument("--digest-file", metavar="FILE", help="a file holding that digest (kept apart from the plan)")
    chk.add_argument("--panel", required=True, metavar="PANEL_LIST", help="the panel list (inputs.json) the run used")
    chk.add_argument("--run", required=True, metavar="RUN_FOLDER", help="the folder python -m paperarena.panel wrote")
    chk.add_argument("--save", metavar="FOLDER", help="also save the matching result as plan-result.json and .md")
    args = ap.parse_args(argv)
    if args.command is None:
        ap.error("choose a command: new or check")
    try:
        if args.command == "new":
            made = new_plan(args.symbols, args.start, args.end, args.candidate, args.question, args.out)
            print("Plan written. No price file was opened and nothing was run.")
            for line in describe(made["plan"]):
                print(line)
            print("")
            print("plan file    %s" % made["path"])
            print("digest file  %s" % made["digest_path"])
            print("")
            print("Plan digest (SHA-256): %s" % made["sha256"])
            print("")
            print("Keep a copy of that digest somewhere apart from this folder before you look at any prices: "
                  "on paper, or in a message to yourself. The check at the end compares the plan with the copy "
                  "you kept.")
            print("This is this computer's file and clock, not a trusted timestamp. Nothing was uploaded.")
            print("Next:  paperarena prepare YOUR-PRICE-FOLDER --plan \"%s\" --out A-NEW-PANEL-FOLDER" % made["path"])
            return 0
        retained = args.digest
        if args.digest_file is not None:
            try:
                with open(args.digest_file, "r", encoding="utf-8") as f:
                    retained = f.read()
            except (OSError, UnicodeDecodeError) as exc:
                raise PlanProblem("digest file %s cannot be read (%s)" % (args.digest_file, exc))
        found = check(args.plan, retained, args.panel, args.run)
        text = render(found, args.plan, args.panel, args.run)
        if found["result"] is None:
            sys.stdout.write(text)
            return 1
        if args.save:
            save_result(found, text, args.save)
        sys.stdout.write(text)
        if args.save:
            print("saved %s and %s in %s" % (RESULT_NAMES[0], RESULT_NAMES[1], os.path.abspath(args.save)))
        return 0
    except PlanProblem as exc:
        for line in exc.lines:
            print(("error: " if not line.startswith(" ") else "") + line, file=sys.stderr)
        print("Nothing was written. Exit status 1.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

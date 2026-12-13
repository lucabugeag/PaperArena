"""Fee attribution for saved arena reports. Read-only companion to arena.py.

    python -m paperarena.attribution REPORT.json
    python -m paperarena.attribution RESULTS_FOLDER --inputs inputs.json --json attribution.json
    python -m paperarena.attribution RESULTS_FOLDER --replay-tapes TAPES_FOLDER

What it does, per archived report ("match"):
  * rebuilds every entrant's cash and holdings from starting cash and the fill
    ledger alone, and checks the rebuild against the cash and holdings the
    report recorded after each fill, the ending equity, and the leaderboard;
  * splits each entrant's net P&L into realized gross P&L on the fills that
    were observed (sale proceeds minus purchase cost) and fees paid;
  * pairs each candidate with the buy-and-hold of the SAME match:
        gross difference   = candidate gross - benchmark gross
        extra orders       = candidate filled orders - benchmark filled orders
        incremental fees   = candidate fees - benchmark fees
        net difference     = gross difference - incremental fees

Same-fill attribution, not a counterfactual. "Gross" means "these exact fills
with the fee lines removed". It is NOT what the strategy would have earned
with no fee: a different fee can change how many shares cash covers, and so
change the fills. The break-even fee is likewise the per-order fee at which
these exact fills would tie buy and hold.

Nothing here trades, reads prices (unless --replay-tapes is given), or touches
the network. Input reports are never modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from decimal import Decimal, ROUND_HALF_EVEN
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

SCHEMA = "paperarena.attribution.report/1"
METHOD = "attribution-1"
ARENA_SCHEMAS = ("paperarena.arena.report/1", "paperarena.arena.report/2")
ENTRANT_ORDER = ["buy_and_hold", "momentum1", "sma5", "breakout10"]
ZERO = Decimal("0")
_PLAIN = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")

DEFINITIONS = [
    "Same-fill attribution: every number is computed from the fills recorded in the archived report. "
    "Nothing is re-simulated and no zero-fee strategy is estimated.",
    "gross_pnl = sale proceeds - purchase cost over the recorded fills. It is realized because every "
    "entrant must end with zero shares (checked).",
    "orders = number of recorded fills. In rules arena-1 each filled order is one fill and pays the fee once.",
    "fees = sum of the fee recorded on each fill. net_pnl = gross_pnl - fees = ending equity - starting cash (checked).",
    "Paired with the buy_and_hold of the same match: gross_difference = candidate gross - benchmark gross; "
    "extra_orders = candidate orders - benchmark orders; incremental_fees = candidate fees - benchmark fees; "
    "net_difference = gross_difference - incremental_fees (checked against the leaderboard).",
    "Break-even fee per filled order: the fee F at which gross_difference - F x extra_orders = 0 on these same "
    "fills. It is shown only when it exists and is not negative. It ignores that another fee could change "
    "share counts and therefore the fills.",
    "Pooled figures add dollars and orders across matches first. The pooled break-even is "
    "sum(gross_difference) / sum(extra_orders); per-match break-evens are never averaged.",
    "A tie is an exact zero difference. Above and below are strict.",
]


class InputProblem(Exception):
    """An archived report that is missing, malformed or inconsistent."""


# ------------------------------------------------------------------ helpers
def _dec(value, what: str) -> Decimal:
    if not isinstance(value, str) or not _PLAIN.match(value):
        raise InputProblem("%s must be plain decimal text, got %r" % (what, value))
    return Decimal(value)


def _int(value, what: str, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise InputProblem("%s must be a whole number of at least %d, got %r" % (what, minimum, value))
    return value


def _need(obj, key: str, kind, where: str):
    if not isinstance(obj, dict) or key not in obj:
        raise InputProblem("%s: missing %r" % (where, key))
    if not isinstance(obj[key], kind) or (kind is int and isinstance(obj[key], bool)):
        raise InputProblem("%s: %r has the wrong type" % (where, key))
    return obj[key]


def _m(x: Decimal) -> str:
    return format(x, "f")


def _frac(x: Decimal) -> Fraction:
    return Fraction(x)


def _frac_text(f: Fraction, places: int = 6) -> str:
    d = (Decimal(f.numerator) / Decimal(f.denominator)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
    return format(d, "f")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------- break-even reasoning
def break_even(gross_difference: Decimal, extra_orders: int, actual_fee: Optional[Decimal] = None) -> dict:
    """Classify gross_difference - F x extra_orders over fees F >= 0.

    kind:
      ahead_below_fee   more orders and ahead before fees: ahead while F < fee, tie at fee
      never_ahead       more orders and not ahead before fees: no fee F >= 0 puts it ahead
      fee_neutral       same number of orders: the fee does not change the difference
      always_ahead      fewer orders and ahead (or level) before fees
      ahead_above_fee   fewer orders and behind before fees: ahead once F > fee, tie at fee
    `fee` is given only for ahead_below_fee and ahead_above_fee (and is 0 in the
    one always_ahead case that ties at a zero fee).
    """
    g, n = gross_difference, extra_orders
    out = {"defined": False, "kind": None, "fee": None, "fee_exact": None, "tie_at_fee": None, "explanation": ""}

    def with_fee(kind, f: Fraction, text):
        out.update(defined=True, kind=kind, fee=_frac_text(f), tie_at_fee=_frac_text(f),
                   fee_exact="%d/%d" % (f.numerator, f.denominator), explanation=text)

    if n > 0:
        if g > 0:
            f = _frac(g) / n
            with_fee("ahead_below_fee", f,
                     "%d more filled orders than buy and hold and %s ahead before fees: on these same fills it "
                     "stays ahead while the fee per filled order is below %s, ties at exactly that fee, and is "
                     "behind above it." % (n, _m(g), _frac_text(f)))
        else:
            out.update(kind="never_ahead", explanation=(
                "%d more filled orders than buy and hold and %s before fees: on these same fills no fee of zero "
                "or more puts it ahead%s." % (n, "level" if g == 0 else "%s behind" % _m(-g),
                                              " (a zero fee would be a tie)" if g == 0 else "")))
            if g == 0:
                out["tie_at_fee"] = "0.000000"
    elif n == 0:
        out.update(kind="fee_neutral", explanation=(
            "Same number of filled orders as buy and hold, so the fee cancels out of the difference: it is %s "
            "at any fee per filled order. No break-even fee exists." % (
                "ahead by %s" % _m(g) if g > 0 else "behind by %s" % _m(-g) if g < 0 else "an exact tie")))
    else:
        fewer = -n
        if g > 0:
            out.update(kind="always_ahead", explanation=(
                "%d fewer filled orders than buy and hold and %s ahead before fees: fees cost it less than the "
                "benchmark, so on these same fills it is ahead at every fee of zero or more. No break-even "
                "fee exists." % (fewer, _m(g))))
        elif g == 0:
            out.update(kind="always_ahead", fee="0.000000", fee_exact="0/1", tie_at_fee="0.000000", explanation=(
                "%d fewer filled orders than buy and hold and level before fees: a zero fee is a tie and any "
                "fee above zero puts it ahead, because the benchmark pays for more orders." % fewer))
        else:
            f = _frac(g) / n          # negative / negative = positive
            with_fee("ahead_above_fee", f,
                     "%d fewer filled orders than buy and hold and %s behind before fees. Fees work in its favour "
                     "here: on these same fills it is behind while the fee per filled order is below %s, ties at "
                     "exactly that fee, and is ahead above it. This is a threshold the fee must EXCEED, not a "
                     "cost it can absorb." % (fewer, _m(-g), _frac_text(f)))
    if actual_fee is not None:
        net = g - actual_fee * n
        out["at_actual_fee"] = "above" if net > 0 else "below" if net < 0 else "tie"
    return out


# ----------------------------------------------------------- one saved report
def analyse_report(report: dict, name: str = "") -> dict:
    """Attribution for one parsed arena report. Raises InputProblem with the
    first inconsistency found; nothing partial is returned."""
    where = name or "report"
    if not isinstance(report, dict):
        raise InputProblem("%s: not a JSON object" % where)
    schema = report.get("schema")
    if schema not in ARENA_SCHEMAS:
        raise InputProblem("%s: schema %r is not an arena report (%s)" % (where, schema, " or ".join(ARENA_SCHEMAS)))
    manifest = _need(report, "manifest", dict, where)
    params = _need(manifest, "parameters", dict, where + " manifest")
    cash0 = _dec(params.get("initial_cash"), "initial_cash")
    fee = _dec(params.get("fee_per_filled_order"), "fee_per_filled_order")
    cap = _int(params.get("share_cap_per_trade"), "share_cap_per_trade", 1)
    if cash0 <= 0 or fee < 0:
        raise InputProblem("%s: initial cash must be positive and the fee not negative" % where)
    board = _need(report, "leaderboard", list, where)
    entrants = _need(report, "entrants", dict, where)
    rows = {}
    for row in board:
        rid = _need(row, "id", str, where + " leaderboard")
        if rid in rows:
            raise InputProblem("%s: %s appears twice in the leaderboard" % (where, rid))
        rows[rid] = row
    if set(rows) != set(entrants):
        raise InputProblem("%s: leaderboard lists %s but entrants holds %s" % (where, sorted(rows), sorted(entrants)))
    bench = [i for i, r in rows.items() if r.get("role") == "benchmark"]
    if len(bench) != 1:
        raise InputProblem("%s: expected exactly one benchmark, found %d" % (where, len(bench)))
    bench_id = bench[0]
    cands = [i for i in rows if i != bench_id]
    if not cands or any(rows[i].get("role") != "candidate" for i in cands):
        raise InputProblem("%s: every other entrant must have role 'candidate'" % where)
    order = [i for i in ENTRANT_ORDER if i in rows] + sorted(i for i in rows if i not in ENTRANT_ORDER)

    result = {}
    for eid in order:
        e = entrants[eid]
        w = "%s %s" % (where, eid)
        fills = _need(e, "fills", list, w)
        cash, held = cash0, 0
        buys = sells = bought = sold = 0
        cost = proceeds = fees = ZERO
        limited = bool(e.get("unfilled_entries"))
        last_date = ""
        for k, f in enumerate(fills, start=1):
            fw = "%s fill %d" % (w, k)
            if not isinstance(f, dict):
                raise InputProblem("%s: not an object" % fw)
            if f.get("entrant") != eid:
                raise InputProblem("%s: belongs to %r" % (fw, f.get("entrant")))
            side = f.get("side")
            qty = _int(f.get("qty"), fw + " qty", 1)
            price = _dec(f.get("price"), fw + " price")
            ffee = _dec(f.get("fee"), fw + " fee")
            date = _need(f, "date", str, fw)
            if price <= 0 or ffee < 0:
                raise InputProblem("%s: price must be positive and fee not negative" % fw)
            if ffee != fee:
                raise InputProblem("%s: fee %s differs from the report's fee per filled order %s"
                                   % (fw, _m(ffee), _m(fee)))
            if date < last_date:
                raise InputProblem("%s: dated %s, before the previous fill %s" % (fw, date, last_date))
            last_date = date
            if side == "buy":
                cash -= qty * price + ffee
                held += qty
                buys, bought, cost = buys + 1, bought + qty, cost + qty * price
                if qty < cap:
                    limited = True
            elif side == "sell":
                if qty > held:
                    raise InputProblem("%s: sells %d with only %d held (long-only)" % (fw, qty, held))
                cash += qty * price - ffee
                held -= qty
                sells, sold, proceeds = sells + 1, sold + qty, proceeds + qty * price
            else:
                raise InputProblem("%s: side must be 'buy' or 'sell', got %r" % (fw, side))
            fees += ffee
            if cash < 0:
                raise InputProblem("%s: cash would be %s (no borrowing)" % (fw, _m(cash)))
            if _dec(f.get("cash_after"), fw + " cash_after") != cash:
                raise InputProblem("%s: recorded cash_after %s, ledger gives %s" % (fw, f.get("cash_after"), _m(cash)))
            if _int(f.get("held_after"), fw + " held_after") != held:
                raise InputProblem("%s: recorded held_after %s, ledger gives %d" % (fw, f.get("held_after"), held))
        if held != 0:
            raise InputProblem("%s: ends holding %d shares; gross P&L is not fully realized" % (w, held))
        gross = proceeds - cost
        net = gross - fees
        if cash != cash0 + net:      # arithmetic identity; guards this module itself
            raise InputProblem("%s: internal ledger identity failed" % w)
        row = rows[eid]
        checks = (("ending_equity", cash), ("net_profit", net), ("fees_paid", fees))
        for key, mine in checks:
            if _dec(row.get(key), "%s leaderboard %s" % (w, key)) != mine:
                raise InputProblem("%s: leaderboard %s is %s, the fill ledger gives %s" % (w, key, row.get(key), _m(mine)))
        if _int(row.get("fills"), w + " leaderboard fills") != len(fills):
            raise InputProblem("%s: leaderboard counts %s fills, the ledger holds %d" % (w, row.get("fills"), len(fills)))
        curve = e.get("equity_at_closes")
        if isinstance(curve, list) and curve:
            if _dec(curve[-1].get("equity"), w + " last equity") != cash or curve[-1].get("held") != 0:
                raise InputProblem("%s: last equity point does not match the ledger's ending cash and zero holding" % w)
        result[eid] = {"role": row["role"], "orders": len(fills), "buy_orders": buys, "sell_orders": sells,
                       "shares_bought": bought, "shares_sold": sold, "purchase_cost": cost, "sale_proceeds": proceeds,
                       "gross_pnl": gross, "fees": fees, "net_pnl": net, "ending_equity": cash,
                       "terminal_holding": 0, "sizing_limited_by_cash": limited}

    audit = report.get("fill_audit")
    if audit is not None:
        flat = [f for eid in order for f in entrants[eid]["fills"]]
        if not isinstance(audit, list) or sorted(map(_key, audit)) != sorted(map(_key, flat)):
            raise InputProblem("%s: fill_audit does not match the entrants' fills" % where)

    b = result[bench_id]
    paired = {}
    for cid in [i for i in order if i != bench_id]:
        c = result[cid]
        gd = c["gross_pnl"] - b["gross_pnl"]
        extra = c["orders"] - b["orders"]
        inc = c["fees"] - b["fees"]
        nd = gd - inc
        if nd != c["net_pnl"] - b["net_pnl"] or inc != fee * extra:
            raise InputProblem("%s %s: paired identity failed" % (where, cid))
        row = rows[cid]
        if _dec(row.get("vs_benchmark_dollars"), "%s %s vs_benchmark_dollars" % (where, cid)) != nd:
            raise InputProblem("%s %s: leaderboard vs_benchmark_dollars is %s, the ledger gives %s"
                               % (where, cid, row.get("vs_benchmark_dollars"), _m(nd)))
        outcome = "above" if nd > 0 else "below" if nd < 0 else "tie"
        if row.get("vs_benchmark") not in (None, outcome):
            raise InputProblem("%s %s: leaderboard says %r, the ledger says %r" % (where, cid, row.get("vs_benchmark"), outcome))
        be = break_even(gd, extra, fee)
        if be["at_actual_fee"] != outcome:
            raise InputProblem("%s %s: break-even reasoning disagrees with the outcome" % (where, cid))
        paired[cid] = {"gross_difference": gd, "extra_orders": extra, "incremental_fees": inc,
                       "net_difference": nd, "outcome": outcome,
                       "before_fees": "above" if gd > 0 else "below" if gd < 0 else "tie",
                       "fees_changed_the_outcome": (gd > 0) != (nd > 0) or (gd < 0) != (nd < 0),
                       "break_even": be}
    # leaderboard order and ranks must follow ending equity
    eq = [(_dec(r["ending_equity"], "ending_equity"), r.get("rank")) for r in board]
    for (e1, r1), (e2, r2) in zip(eq, eq[1:]):
        if e1 < e2 or (e1 == e2) != (r1 == r2) or (isinstance(r1, int) and isinstance(r2, int) and r1 > r2):
            raise InputProblem("%s: leaderboard ranks do not follow ending equity" % where)
    if "beat_benchmark" in report:
        mine = sorted(c for c, p in paired.items() if p["outcome"] == "above")
        if not isinstance(report["beat_benchmark"], list) or sorted(report["beat_benchmark"]) != mine:
            raise InputProblem("%s: beat_benchmark %r does not match the ledger %r" % (where, report["beat_benchmark"], mine))

    bounds = manifest.get("date_bounds") if isinstance(manifest.get("date_bounds"), dict) else {}
    inp = manifest.get("input") if isinstance(manifest.get("input"), dict) else {}
    notes = []
    limited = [i for i in order if result[i]["sizing_limited_by_cash"]]
    if limited:
        notes.append("Cash limited the share count or blocked an entry for %s. The fee is part of that limit, so a "
                     "different fee could have changed these fills. Read the break-even figures for this match "
                     "with extra care." % ", ".join(limited))
    return {
        "arena_schema": schema, "engine_version": manifest.get("engine_version"),
        "rules_version": manifest.get("rules_version"),
        "parameters": {"initial_cash": _m(cash0), "fee_per_filled_order": _m(fee), "share_cap_per_trade": cap,
                       "holdout_start": params.get("holdout_start"), "symbol_label": params.get("symbol_label")},
        "input": {"file_name": inp.get("file_name"), "file_sha256": inp.get("file_sha256")},
        "evaluation": {"first_session": bounds.get("evaluation_first_session"),
                       "last_session": bounds.get("evaluation_last_session"),
                       "sessions": bounds.get("evaluation_sessions")},
        "benchmark": bench_id, "entrants": result, "paired": paired, "notes": notes,
        "checks_passed": [
            "cash and holdings after every fill rebuilt from starting cash",
            "every entrant ends with zero shares",
            "ending equity, net profit, fees and fill count equal the leaderboard",
            "net difference vs buy and hold equals the leaderboard",
            "leaderboard ranks follow ending equity",
            "every fill carries the report's fee per filled order",
        ],
    }


def _key(f) -> str:
    return json.dumps(f, sort_keys=True) if isinstance(f, dict) else repr(f)


# ------------------------------------------------------------------ the panel
def pool(matches: List[dict]) -> dict:
    """Add dollars and orders across matches. Break-even is computed from the
    sums, and only when every match used the same cash, fee and cap."""
    if not matches:
        return {}
    keys = ("initial_cash", "fee_per_filled_order", "share_cap_per_trade")
    common = all(all(m["parameters"][k] == matches[0]["parameters"][k] for k in keys) for m in matches)
    cand_sets = [tuple(m["paired"]) for m in matches]
    same_candidates = all(c == cand_sets[0] for c in cand_sets)
    out = {"matches": len(matches), "common_parameters": common, "same_candidates": same_candidates,
           "parameters": {k: matches[0]["parameters"][k] for k in keys} if common else None, "per_candidate": {}}
    if not same_candidates:
        out["note"] = "The matches do not have the same candidates, so nothing is pooled."
        return out
    for cid in cand_sets[0]:
        ps = [m["paired"][cid] for m in matches]
        nets = sorted(p["net_difference"] for p in ps)
        n = len(nets)
        median = nets[n // 2] if n % 2 else (nets[n // 2 - 1] + nets[n // 2]) / 2
        g = sum((p["gross_difference"] for p in ps), ZERO)
        inc = sum((p["incremental_fees"] for p in ps), ZERO)
        net = sum(nets, ZERO)
        extra = sum(p["extra_orders"] for p in ps)
        row = {
            "wins": sum(p["outcome"] == "above" for p in ps), "ties": sum(p["outcome"] == "tie" for p in ps),
            "losses": sum(p["outcome"] == "below" for p in ps),
            "wins_before_fees": sum(p["before_fees"] == "above" for p in ps),
            "ties_before_fees": sum(p["before_fees"] == "tie" for p in ps),
            "losses_before_fees": sum(p["before_fees"] == "below" for p in ps),
            "sum_gross_difference": g, "sum_incremental_fees": inc, "sum_net_difference": net,
            "sum_extra_orders": extra,
            "mean_net_difference": _frac_text(_frac(net) / n), "median_net_difference": median,
            "mean_gross_difference": _frac_text(_frac(g) / n),
        }
        if common:
            row["pooled_break_even"] = break_even(g, extra, Decimal(matches[0]["parameters"]["fee_per_filled_order"]))
            row["pooled_break_even"]["basis"] = "sum of gross differences / sum of extra orders over %d matches" % n
        else:
            row["pooled_break_even"] = {"defined": False, "kind": "not_pooled", "fee": None, "fee_exact": None,
                                        "tie_at_fee": None,
                                        "explanation": "The matches use different cash, fee or cap, so a single "
                                                       "per-order fee has no common meaning. No pooled break-even."}
        out["per_candidate"][cid] = row
    return out


# ------------------------------------------------------------------- loading
def collect_paths(targets: List[str]) -> Tuple[List[str], List[dict]]:
    """Report files named directly, plus every *.json directly inside a named
    folder (sorted by name, not recursive)."""
    files, problems = [], []
    for t in targets:
        if os.path.isdir(t):
            found = sorted(n for n in os.listdir(t) if n.lower().endswith(".json") and os.path.isfile(os.path.join(t, n)))
            if not found:
                problems.append({"file": t, "problem": "folder holds no .json files"})
            files += [os.path.join(t, n) for n in found]
        elif os.path.isfile(t):
            files.append(t)
        else:
            problems.append({"file": t, "problem": "no such file or folder"})
    return files, problems


def load_one(path: str) -> Tuple[Optional[bytes], Optional[dict], Optional[str]]:
    """(bytes, parsed report, problem). The file is read once; the digest and
    the analysis use the same bytes."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        return None, None, "cannot be read: %s" % exc
    try:
        report = json.loads(data.decode("utf-8"), parse_constant=_no_constants)
    except (ValueError, UnicodeDecodeError) as exc:
        return data, None, "not valid JSON: %s" % exc
    return data, report, None


def _no_constants(name):
    raise ValueError("%s is not allowed" % name)


_SHA = re.compile(r"^[0-9a-f]{64}$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
PANEL_REQUIRED = ("id", "sha256", "holdout_start", "symbol")
PANEL_OPTIONAL = ("end", "rows", "csv")


def _panel_entry_problems(entry) -> List[str]:
    """Shape problems of one panel-list entry. Identity fields are mandatory."""
    if not isinstance(entry, dict):
        return ["entry is not an object"]
    out = []
    for key in PANEL_REQUIRED:
        if key not in entry:
            out.append("required field %r is missing" % key)
        elif not isinstance(entry[key], str) or not entry[key].strip() or entry[key] != entry[key].strip():
            out.append("required field %r must be non-empty text, got %r" % (key, entry[key]))
    if isinstance(entry.get("sha256"), str) and entry["sha256"].strip() and not _SHA.match(entry["sha256"]):
        out.append("'sha256' must be 64 lowercase hex characters, got %r" % entry["sha256"])
    if isinstance(entry.get("holdout_start"), str) and entry["holdout_start"].strip() \
            and not _DATE.match(entry["holdout_start"]):
        out.append("'holdout_start' must be YYYY-MM-DD, got %r" % entry["holdout_start"])
    if "end" in entry and (not isinstance(entry["end"], str) or not _DATE.match(entry["end"])):
        out.append("'end' must be a YYYY-MM-DD date when supplied, got %r" % (entry["end"],))
    if "rows" in entry and (not isinstance(entry["rows"], int) or isinstance(entry["rows"], bool) or entry["rows"] < 1):
        out.append("'rows' must be a whole number of at least 1 when supplied, got %r" % (entry["rows"],))
    if "csv" in entry and (not isinstance(entry["csv"], str) or not _basename(entry["csv"])):
        out.append("'csv' must be a file path when supplied, got %r" % (entry["csv"],))
    return out


def _basename(path: str) -> str:
    """File name of a path written with / or \\ separators."""
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def check_expected(reports: Dict[str, dict], inputs_path: str) -> List[dict]:
    """Compare the valid reports with a panel list like stock-panel/inputs.json:

        {"matches": [{"id", "sha256", "holdout_start", "symbol", "end"?, "rows"?, "csv"?}]}

    `reports` maps a report id (file name without .json) to the parsed arena
    report. Every entry must carry id, sha256, holdout_start and symbol as
    non-empty text, and they must equal the report's tape digest, holdout
    start and symbol label. When supplied, `end` must equal the last
    evaluation session, `rows` the warm-up plus evaluation session count, and
    the file name of `csv` the tape file name in the report's manifest.
    Any problem is returned; the caller treats any problem as fatal.
    """
    name = os.path.basename(inputs_path)
    try:
        with open(inputs_path, "rb") as f:
            spec = json.loads(f.read().decode("utf-8"), parse_constant=_no_constants)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return [{"file": inputs_path, "problem": "panel list unreadable: %s" % exc}]
    entries = spec.get("matches") if isinstance(spec, dict) else None
    if not isinstance(entries, list) or not entries:
        return [{"file": name, "problem": "panel list must be an object with a non-empty 'matches' list"}]
    problems, expected = [], {}
    for n, entry in enumerate(entries, start=1):
        label = entry["id"] if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"].strip() \
            else "entry %d" % n
        bad = _panel_entry_problems(entry)
        for b in bad:
            problems.append({"file": "%s %s" % (name, label), "problem": "panel list: " + b})
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"].strip():
            if entry["id"] in expected:
                problems.append({"file": "%s %s" % (name, label), "problem": "panel list: id listed twice"})
            expected[entry["id"]] = entry if not bad else None
    for mid in sorted(set(expected) - set(reports)):
        problems.append({"file": mid, "problem": "listed in %s but no valid report was supplied" % name})
    for mid in sorted(set(reports) - set(expected)):
        problems.append({"file": mid, "problem": "report supplied but not listed in %s" % name})
    for mid in sorted(set(reports) & set(expected)):
        want = expected[mid]
        if want is None:
            continue                       # its shape problems are already listed
        man = reports[mid].get("manifest") or {}
        params = man.get("parameters") or {}
        bounds = man.get("date_bounds") or {}
        tape = man.get("input") or {}
        checks = [("input tape sha256", tape.get("file_sha256"), want["sha256"]),
                  ("holdout start", params.get("holdout_start"), want["holdout_start"]),
                  ("symbol", params.get("symbol_label"), want["symbol"])]
        if "end" in want:
            checks.append(("last evaluation session", bounds.get("evaluation_last_session"), want["end"]))
        if "rows" in want:
            w, e = bounds.get("warmup_sessions"), bounds.get("evaluation_sessions")
            got = w + e if isinstance(w, int) and isinstance(e, int) and not isinstance(w, bool) \
                and not isinstance(e, bool) else None
            checks.append(("warm-up plus evaluation session count", got, want["rows"]))
        if "csv" in want:
            checks.append(("tape file name", tape.get("file_name"), _basename(want["csv"])))
        for what, got, exp in checks:
            if got != exp or type(got) is not type(exp):
                problems.append({"file": mid, "problem": "%s is %r, the panel list says %r" % (what, got, exp)})
    return problems


def replay(match_id: str, data: bytes, report: dict, tapes_dir: str) -> Optional[str]:
    """Re-run the archived match with the installed engine on the tape named
    in its manifest and compare the bytes. Returns a problem, or None."""
    from . import __version__
    from . import arena
    man = report["manifest"]
    if man.get("engine_version") != __version__ or man.get("rules_version") != arena.RULES_VERSION \
            or report.get("schema") != arena.SCHEMA:
        return ("cannot be replayed with this engine (%s, %s, %s): the report was made by %s, %s, %s"
                % (__version__, arena.RULES_VERSION, arena.SCHEMA, man.get("engine_version"),
                   man.get("rules_version"), report.get("schema")))
    name = (man.get("input") or {}).get("file_name")
    if not isinstance(name, str) or os.path.basename(name) != name or not name:
        return "manifest has no usable input file name"
    tape = os.path.join(tapes_dir, name)
    if not os.path.isfile(tape):
        return "tape %s not found in %s" % (name, tapes_dir)
    p = man["parameters"]
    try:
        again = arena.run_file(tape, p["holdout_start"], p["initial_cash"], p["share_cap_per_trade"],
                               p["fee_per_filled_order"], p["symbol_label"], engine_version=__version__)
    except Exception as exc:                      # any refusal by the engine is a replay failure
        return "replay failed: %s" % exc
    if again["manifest"]["input"]["file_sha256"] != man["input"].get("file_sha256"):
        return "tape %s has a different sha256 from the one the report was made from" % name
    if arena.report_json(again).encode("utf-8") != data:
        return "replay produced different bytes from the archived report"
    return None


def run(targets: List[str], inputs_path: Optional[str] = None, expect: Optional[int] = None,
        replay_tapes: Optional[str] = None) -> dict:
    """Analyse every report. `complete` is True only if there is no problem at
    all; pooled figures are attached only then (see main for --allow-partial)."""
    from . import __version__
    files, problems = collect_paths(targets)
    inputs, matches, raw, parsed = [], {}, {}, {}
    seen_runs: Dict[tuple, str] = {}
    for path in files:
        base = os.path.basename(path)
        mid = base[:-5] if base.lower().endswith(".json") else base
        data, report, problem = load_one(path)
        entry = {"file_name": base, "sha256": sha256_bytes(data) if data is not None else None,
                 "bytes": len(data) if data is not None else None, "status": "ok"}
        result = None
        if problem is None:
            try:
                result = analyse_report(report, base)
            except InputProblem as exc:
                problem = str(exc)
            except (KeyError, TypeError, AttributeError, ValueError, ArithmeticError) as exc:
                problem = "malformed report: %s: %s" % (type(exc).__name__, exc)
        if problem is None and mid in matches:
            problem = "a second file with the id %s" % mid
        if problem is None:
            run_key = (result["input"]["file_sha256"], json.dumps(result["parameters"], sort_keys=True))
            if result["input"]["file_sha256"] and run_key in seen_runs:
                problem = "same tape and parameters as %s: counting it twice would double-weight that match" % seen_runs[run_key]
            else:
                seen_runs[run_key] = base
        if problem is None and replay_tapes:
            problem = replay(mid, data, report, replay_tapes)
            entry["replayed"] = problem is None
        if problem is None:
            result["id"] = mid
            result["report_file"] = base
            result["report_sha256"] = entry["sha256"]
            matches[mid] = result
            raw[mid] = data
            parsed[mid] = report
        else:
            entry["status"] = "excluded"
            entry["problem"] = problem
            problems.append({"file": base, "problem": problem})
        inputs.append(entry)
    if inputs_path:
        problems += check_expected(parsed, inputs_path)
    if expect is not None and len(matches) != expect:
        problems.append({"file": "(panel)", "problem": "expected %d valid reports, found %d" % (expect, len(matches))})
    if not matches and not problems:
        problems.append({"file": "(panel)", "problem": "no reports"})
    ordered = [matches[k] for k in sorted(matches)]
    inputs.sort(key=lambda i: i["file_name"])           # same bytes whatever order the files were named in
    return {"schema": SCHEMA, "method": METHOD, "engine_version": __version__, "definitions": DEFINITIONS,
            "inputs": inputs, "problems": problems, "complete": not problems,
            "checked_against_panel_list": os.path.basename(inputs_path) if inputs_path else None,
            "replayed_from_tapes": bool(replay_tapes),
            "matches": ordered, "panel": pool(ordered) if ordered else {}}


# -------------------------------------------------------------------- output
def _jsonable(x):
    if isinstance(x, Decimal):
        return _m(x)
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    return x


def to_json(result: dict) -> str:
    """Sorted keys, two-space indent, LF, no timestamps or folders: the same
    report files give the same bytes."""
    return json.dumps(_jsonable(result), sort_keys=True, indent=2, ensure_ascii=True) + "\n"


def _signed(x: Decimal) -> str:
    return ("+" if x > 0 else "") + _m(x)


def _be_short(be: dict) -> str:
    k = be["kind"]
    if k == "ahead_below_fee":
        return "ahead if fee < %s" % _cents(be["fee"])
    if k == "ahead_above_fee":
        return "ahead only if fee > %s" % _cents(be["fee"])
    if k == "never_ahead":
        return "none: not ahead at any fee"
    if k == "always_ahead":
        return "none: ahead at any fee" + (" above 0" if be["fee"] else "")
    if k == "fee_neutral":
        return "none: fee cancels out"
    return "not pooled"


def _cents(text: str) -> str:
    return format(Decimal(text).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN), "f")


def render_text(result: dict, partial_allowed: bool = False) -> str:
    out = ["PaperArena fee attribution (%s, same-fill, not a zero-fee counterfactual)" % result["method"]]
    out.append("reports read: %d | valid: %d | problems: %d" % (
        len(result["inputs"]), len(result["matches"]), len(result["problems"])))
    for p in result["problems"]:
        out.append("PROBLEM  %s: %s" % (p["file"], p["problem"]))
    show_matches = result["complete"] or partial_allowed
    if not show_matches:
        out.append("")
        out.append("No attribution is shown because the inputs are not all valid. Fix or remove the files above, "
                   "or pass --allow-partial to see the valid ones clearly marked as partial.")
        return "\n".join(out) + "\n"
    if not result["complete"]:
        out.append("PARTIAL RESULT: the problems above mean this is NOT the whole panel.")
    for m in result["matches"]:
        p = m["parameters"]
        out.append("")
        out.append("%s  (%s, %s to %s, cash %s, cap %d, fee %s per filled order, tape sha256 %s)" % (
            m["id"], p["symbol_label"], m["evaluation"]["first_session"], m["evaluation"]["last_session"],
            p["initial_cash"], p["share_cap_per_trade"], p["fee_per_filled_order"],
            (m["input"]["file_sha256"] or "unknown")[:12]))
        head = "  %-13s %6s %11s %8s %11s | %11s %7s %9s %11s  %s" % (
            "entrant", "orders", "gross P&L", "fees", "net P&L", "gross diff", "extra", "incr fee", "net diff",
            "break-even fee per filled order (same fills)")
        out.append(head)
        out.append("  " + "-" * (len(head) - 2))
        for eid, e in m["entrants"].items():
            left = "  %-13s %6d %11s %8s %11s" % (eid, e["orders"], _signed(e["gross_pnl"]), _m(e["fees"]),
                                                  _signed(e["net_pnl"]))
            if eid == m["benchmark"]:
                out.append(left + " | %11s %7s %9s %11s  %s" % ("-", "-", "-", "-", "benchmark"))
            else:
                q = m["paired"][eid]
                out.append(left + " | %11s %+7d %9s %11s  %s" % (
                    _signed(q["gross_difference"]), q["extra_orders"], _signed(q["incremental_fees"]),
                    _signed(q["net_difference"]), _be_short(q["break_even"])))
        for note in m["notes"]:
            out.append("  note: " + note)
    panel = result["panel"]
    if panel and panel.get("per_candidate"):
        out.append("")
        label = "PARTIAL panel" if not result["complete"] else "Panel"
        out.append("%s: %d matches, each candidate against the buy and hold of the same match" % (label, panel["matches"]))
        head = "  %-11s %9s %11s %12s %7s %10s %11s %10s %10s  %s" % (
            "candidate", "W/T/L", "W/T/L gross", "sum gross", "extra", "sum fees", "sum net", "mean net",
            "median net", "pooled break-even fee (sums, same fills)")
        out.append(head)
        out.append("  " + "-" * (len(head) - 2))
        for cid, r in panel["per_candidate"].items():
            out.append("  %-11s %9s %11s %12s %+7d %10s %11s %10s %10s  %s" % (
                cid, "%d/%d/%d" % (r["wins"], r["ties"], r["losses"]),
                "%d/%d/%d" % (r["wins_before_fees"], r["ties_before_fees"], r["losses_before_fees"]),
                _signed(r["sum_gross_difference"]), r["sum_extra_orders"], _signed(r["sum_incremental_fees"]),
                _signed(r["sum_net_difference"]), _signed(Decimal(_cents(r["mean_net_difference"]))),
                _signed(r["median_net_difference"]), _be_short(r["pooled_break_even"])))
        out.append("  W/T/L is after fees; W/T/L gross is the same count on gross differences. Dollars are sums over "
                   "matches; the pooled break-even divides summed dollars by summed extra orders.")
        for cid, r in panel["per_candidate"].items():
            out.append("  %s: %s" % (cid, r["pooled_break_even"]["explanation"]))
    elif panel.get("note"):
        out.append("")
        out.append(panel["note"])
    out.append("")
    out.append("Reading this table")
    for d in result["definitions"]:
        out.append("- " + d)
    return "\n".join(out) + "\n"


# ----------------------------------------------------------------------- CLI
def _same_file(a: str, b: str) -> bool:
    try:
        if os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b):
            return True
    except OSError:
        return True
    ra, rb = os.path.realpath(a), os.path.realpath(b)
    return ra.casefold() == rb.casefold()


def _inside(path: str, folder: str) -> bool:
    parent = os.path.dirname(os.path.realpath(path)).casefold()
    return parent == os.path.realpath(folder).casefold()


def check_output_path(out: str, targets: List[str], files: List[str], protected: List[str]) -> None:
    """Refuse an output that could damage or pollute the inputs."""
    for f in files + protected:
        if f and _same_file(out, f):
            raise ValueError("--json %s names an input file (%s); choose another output file" % (out, f))
    for t in targets:
        if os.path.isdir(t) and _inside(out, t):
            raise ValueError("--json %s is inside the reports folder %s; it would be read as a report next time. "
                             "Write it somewhere else." % (out, t))
    if os.path.isdir(out):
        raise ValueError("--json %s is a folder" % out)
    if os.path.exists(out):
        try:
            with open(out, "rb") as f:
                old = json.loads(f.read().decode("utf-8"))
            mine = isinstance(old, dict) and old.get("schema") == SCHEMA
        except (OSError, ValueError, UnicodeDecodeError):
            mine = False
        if not mine:
            raise ValueError("--json %s already exists and is not an attribution report; it will not be replaced" % out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m paperarena.attribution",
        description="Same-fill fee attribution for saved arena reports. Offline and read-only.")
    ap.add_argument("reports", nargs="+", help="arena report .json files, or folders holding them")
    ap.add_argument("--json", metavar="FILE", help="also write the attribution as JSON (not inside a reports folder)")
    ap.add_argument("--inputs", metavar="FILE",
                    help="panel list such as inputs.json. Each entry needs id, sha256, holdout_start and symbol; "
                         "end, rows and csv are checked when present. Every listed id must have a valid, "
                         "matching report and no other report may be present")
    ap.add_argument("--expect", type=int, metavar="N", help="require exactly N valid reports")
    ap.add_argument("--replay-tapes", metavar="FOLDER", help="re-run each match on the tape named in its manifest "
                                                             "and require byte-identical reports")
    ap.add_argument("--allow-partial", action="store_true",
                    help="show and write the valid reports even if others are bad; marked PARTIAL, exit code 2")
    args = ap.parse_args(argv)
    try:
        files, _ = collect_paths(args.reports)
        if args.json:
            check_output_path(args.json, args.reports, files, [args.inputs] if args.inputs else [])
        if args.replay_tapes and not os.path.isdir(args.replay_tapes):
            raise ValueError("--replay-tapes %s is not a folder" % args.replay_tapes)
        result = run(args.reports, args.inputs, args.expect, args.replay_tapes)
    except (OSError, ValueError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        print("No result was produced.", file=sys.stderr)
        return 1
    sys.stdout.write(render_text(result, args.allow_partial))
    ok = result["complete"]
    if not ok and not args.allow_partial:
        print("error: %d problem(s) with the inputs. No attribution was produced." % len(result["problems"]),
              file=sys.stderr)
        return 1
    if args.json:
        if not ok:
            result = dict(result, partial=True)
        text = to_json(result)
        with open(args.json, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print("JSON attribution written to %s (sha256 %s)" % (args.json, sha256_bytes(text.encode("utf-8"))))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())

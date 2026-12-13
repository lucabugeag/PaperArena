"""Run a whole panel of arena matches from a panel list and its tapes.

After installation:

    python -m paperarena.panel PANEL_LIST --out NEW_FOLDER

PANEL_LIST is a JSON file like panel/inputs.json:

    {"matches": [{"id": "ABC-2020-01", "symbol": "ABC", "holdout_start": "2020-01-02",
                  "csv": "tapes/ABC-2020-01.csv", "sha256": "<64 hex>", "end": "...", "rows": 71}]}

`csv` is relative to the panel list's own folder. `end` and `rows` are
optional and are verified when present.

Only the panel list and the tapes it names are read. Every match is run with
the frozen arena-1 rules and their fixed defaults (there are no options for
cash, share cap, fee or strategies). The reports are then audited by the
strict fee attribution (panel list, ledgers, byte-identical replay from the
tapes). Everything is built in a hidden staging folder and moved into
NEW_FOLDER only when every step has passed, so a failed run leaves no
results behind and never touches files already there.

NEW_FOLDER receives:
    results/<id>.json   the arena report of each match, byte for byte what
                        `python -m paperarena arena --json` writes
    attribution.json    the strict, replayed fee attribution of the panel
    overview.html       a stand-alone page to open in a browser (no network)
    run.json            the completion record, written last: digests of the
                        panel list, every tape and every output file

run.json is the completion marker. A NEW_FOLDER that did not exist appears in
one step, already complete. A NEW_FOLDER that already existed receives the
items one at a time with run.json last, so if the process is interrupted
during that move (power cut, killed process) the folder can hold results/ or
attribution.json without run.json: that is an unfinished run, not a result.
Delete those items (or pick a new folder) and run again.

Optional top-level fields of the panel list: "synthetic": true puts a clear
"Synthetic example" notice on the overview; "description": "..." is shown
there as text. The tool cannot know where prices came from.

Exit status: 0 complete, 1 refused or failed (nothing written), 2 bad usage.
Offline. Simulated results on the supplied tapes; no claim about the future.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sys
import tempfile
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from . import __version__, arena, attribution

SCHEMA = "paperarena.panel.run/1"
OUTPUT_NAMES = ("results", "attribution.json", "overview.html", "run.json")   # run.json is moved in last
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_RESERVED = {"con", "prn", "aux", "nul"} | {"com%d" % i for i in range(1, 10)} | {"lpt%d" % i for i in range(1, 10)}


class PanelProblem(Exception):
    """The run is refused or failed. Nothing is written to the destination."""

    def __init__(self, lines):
        self.lines = [lines] if isinstance(lines, str) else list(lines)
        super().__init__("\n".join(self.lines))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(path)).casefold()


def _within(path: str, folder: str) -> bool:
    p, f = _real(path), _real(folder)
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


# ------------------------------------------------------------- the panel list
def read_panel_list(path: str) -> Tuple[bytes, List[dict], str]:
    """Read and validate the panel list. Returns (its bytes, entries with the
    resolved tape path added as '_tape', the one folder that holds the tapes).
    Every problem found is reported together."""
    if not os.path.isfile(path):
        raise PanelProblem("panel list %s not found" % path)
    try:
        with open(path, "rb") as f:
            data = f.read()
        spec = json.loads(data.decode("utf-8"), parse_constant=attribution._no_constants)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise PanelProblem("panel list %s is not readable JSON: %s" % (path, exc))
    entries = spec.get("matches") if isinstance(spec, dict) else None
    if not isinstance(entries, list) or not entries:
        raise PanelProblem("panel list %s must be an object with a non-empty 'matches' list" % path)
    base = os.path.dirname(os.path.abspath(path))
    problems, out, seen_ids, seen_runs = [], [], {}, {}
    if "synthetic" in spec and not isinstance(spec["synthetic"], bool):
        problems.append("'synthetic' must be true or false when supplied, got %r" % (spec["synthetic"],))
    if "description" in spec and (not isinstance(spec["description"], str) or len(spec["description"]) > 300):
        problems.append("'description' must be text of at most 300 characters when supplied")
    for n, entry in enumerate(entries, start=1):
        label = "entry %d" % n
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"].strip():
            label = "%s (entry %d)" % (entry["id"], n)
        bad = attribution._panel_entry_problems(entry)
        if isinstance(entry, dict) and "csv" not in entry:
            bad.append("required field 'csv' is missing (the tape, relative to the panel list's folder)")
        if bad:
            problems += ["%s: %s" % (label, b) for b in bad]
            continue
        mid, csv_rel = entry["id"], entry["csv"]
        if not _ID.match(mid) or mid.endswith(".") or mid.split(".")[0].lower() in _RESERVED:
            problems.append("%s: 'id' becomes a file name, so use letters, digits, '.', '_' and '-' only" % label)
            continue
        if mid.casefold() in seen_ids:
            problems.append("%s: duplicate match: id already used by entry %d" % (label, seen_ids[mid.casefold()]))
            continue
        seen_ids[mid.casefold()] = n
        run_key = (entry["sha256"], entry["holdout_start"])
        if run_key in seen_runs:
            problems.append("%s: duplicate match: same tape (sha256) and holdout start as %s; counting it twice "
                            "would double-weight that match" % (label, seen_runs[run_key]))
            continue
        seen_runs[run_key] = mid
        rel = csv_rel.replace("\\", "/")
        if os.path.isabs(csv_rel) or re.match(r"^[A-Za-z]:", rel) or rel.startswith("/") \
                or any(part in ("..", "") for part in rel.split("/")):
            problems.append("%s: 'csv' must be a plain relative path under the panel list's folder, got %r"
                            % (label, csv_rel))
            continue
        tape = os.path.join(base, *rel.split("/"))
        if not os.path.isfile(tape):
            problems.append("%s: tape %s not found (looked for %s)" % (label, csv_rel, tape))
            continue
        out.append(dict(entry, _tape=tape))
    folders = sorted(set(os.path.dirname(e["_tape"]) for e in out))
    if len(folders) > 1:
        problems.append("the tapes must all be in one folder, but the panel list names %d: %s"
                        % (len(folders), ", ".join(os.path.relpath(f, base) for f in folders)))
    names: Dict[str, str] = {}
    for e in out:
        key = os.path.basename(e["_tape"]).casefold()
        if key in names and names[key] != os.path.basename(e["_tape"]):
            problems.append("%s: tape names %s and %s differ only in letter case" % (e["id"], names[key],
                                                                                    os.path.basename(e["_tape"])))
        names[key] = os.path.basename(e["_tape"])
    if problems:
        raise PanelProblem(["the panel list %s was refused:" % os.path.basename(path)] + ["  " + p for p in problems])
    return data, out, folders[0]


def check_destination(out_dir: str, list_path: str, tapes_dir: str) -> None:
    """The destination may be new, or an existing folder as long as none of
    the names this run writes is already there. It may not be the panel list's
    folder or the tapes folder (or inside the tapes folder)."""
    if os.path.exists(out_dir) and not os.path.isdir(out_dir):
        raise PanelProblem("--out %s exists and is not a folder" % out_dir)
    if _real(out_dir) == _real(os.path.dirname(os.path.abspath(list_path))):
        raise PanelProblem("--out %s is the panel list's own folder; choose a new folder so the supplied files "
                           "stay as they are" % out_dir)
    if _within(out_dir, tapes_dir):
        raise PanelProblem("--out %s is the tapes folder or inside it; choose another folder" % out_dir)
    if os.path.isdir(out_dir):
        present = set(n.casefold() for n in os.listdir(out_dir))
        taken = [n for n in OUTPUT_NAMES if n.casefold() in present]
        if taken:
            raise PanelProblem("--out %s already holds %s; nothing there is replaced. Choose a new folder."
                               % (out_dir, ", ".join(taken)))


# ------------------------------------------------------------------- running
def run_matches(entries: List[dict]) -> Dict[str, bytes]:
    """Run every listed tape with the frozen defaults. Returns {id: report
    bytes}. Any failure refuses the whole panel."""
    reports, problems = {}, []
    for e in entries:
        mid = e["id"]
        try:
            report = arena.run_file(e["_tape"], e["holdout_start"], symbol=e["symbol"], engine_version=__version__)
        except Exception as exc:                       # any refusal by the engine fails the panel
            problems.append("%s: %s" % (mid, exc))
            continue
        got = report["manifest"]["input"]["file_sha256"]
        if got != e["sha256"]:
            problems.append("%s: wrong hash: tape %s has sha256 %s, the panel list says %s"
                            % (mid, e["csv"], got, e["sha256"]))
            continue
        bounds = report["manifest"]["date_bounds"]
        if "end" in e and bounds["evaluation_last_session"] != e["end"]:
            problems.append("%s: the tape's final session is %s, the panel list declares end %s"
                            % (mid, bounds["evaluation_last_session"], e["end"]))
            continue
        used = bounds["warmup_sessions"] + bounds["evaluation_sessions"]
        if "rows" in e and used != e["rows"]:
            problems.append("%s: %d warm-up plus evaluation sessions, the panel list declares rows %d"
                            % (mid, used, e["rows"]))
            continue
        reports[mid] = arena.report_json(report).encode("utf-8")
    if problems:
        raise PanelProblem(["the panel was refused before any result was written:"] + ["  " + p for p in problems])
    return reports


def build(list_path: str, staging: str, name: Optional[str] = None) -> dict:
    """Validate, run, audit and write the complete output set into `staging`
    (an empty folder). Raises PanelProblem; the caller removes `staging`."""
    list_bytes, entries, tapes_dir = read_panel_list(list_path)
    reports = run_matches(entries)
    results = os.path.join(staging, "results")
    os.mkdir(results)
    for mid, data in reports.items():
        with open(os.path.join(results, mid + ".json"), "wb") as f:
            f.write(data)
    audit = attribution.run([results], list_path, len(entries), tapes_dir)
    if not audit["complete"]:
        raise PanelProblem(["the panel failed the strict fee-attribution audit, so no result was written:"]
                           + ["  %s: %s" % (p["file"], p["problem"]) for p in audit["problems"]])
    attribution_text = attribution.to_json(audit)
    doc = json.loads(attribution_text)
    panel_name = name or os.path.basename(os.path.dirname(os.path.abspath(list_path))) or "panel"
    spec = json.loads(list_bytes.decode("utf-8"))
    info = {"name": panel_name, "list_file": os.path.basename(list_path), "list_sha256": _sha(list_bytes),
            "synthetic": spec.get("synthetic") is True, "description": spec.get("description") or ""}
    files = {"attribution.json": attribution_text.encode("utf-8"),
             "overview.html": render_overview(doc, info).encode("utf-8")}
    for fname, data in files.items():
        with open(os.path.join(staging, fname), "wb") as f:
            f.write(data)
    digests = {"results/%s.json" % mid: {"sha256": _sha(data), "bytes": len(data)} for mid, data in reports.items()}
    digests.update({k: {"sha256": _sha(v), "bytes": len(v)} for k, v in files.items()})
    record = {"schema": SCHEMA, "status": "complete", "panel": panel_name,
              "panel_list": {"file_name": info["list_file"], "sha256": info["list_sha256"],
                             "declared_synthetic": info["synthetic"], "description": info["description"]},
              "engine_version": __version__, "rules_version": arena.RULES_VERSION, "arena_schema": arena.SCHEMA,
              "attribution_method": attribution.METHOD,
              "parameters": {"initial_cash": arena.DEFAULT_CASH, "share_cap_per_trade": arena.DEFAULT_CAP,
                             "fee_per_filled_order": arena.DEFAULT_FEE, "warmup_sessions": arena.WARMUP},
              "matches": [{"id": e["id"], "symbol": e["symbol"], "holdout_start": e["holdout_start"],
                           "tape_file": os.path.basename(e["_tape"]), "tape_sha256": e["sha256"],
                           "report": "results/%s.json" % e["id"]} for e in sorted(entries, key=lambda e: e["id"])],
              "checks": ["panel list validated before running (identity fields, tape present, no duplicate match)",
                         "every tape's sha256 equals the panel list", "declared end and rows verified where given",
                         "every ledger reconciled by the fee attribution",
                         "every report replayed byte-identically from its tape"],
              "files": digests}
    with open(os.path.join(staging, "run.json"), "wb") as f:
        f.write((json.dumps(record, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("utf-8"))
    return {"audit": doc, "record": record, "info": info}


def _existing_ancestor(path: str) -> str:
    p = os.path.abspath(path)
    while not os.path.isdir(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def run_panel(list_path: str, out_dir: str, name: Optional[str] = None) -> dict:
    """All or nothing: the destination is only touched after every check has
    passed, and run.json arrives last."""
    list_path, out_dir = os.path.abspath(list_path), os.path.abspath(out_dir)
    _, _, tapes_dir = read_panel_list(list_path)
    check_destination(out_dir, list_path, tapes_dir)
    out_parent = os.path.dirname(out_dir)
    if os.path.isdir(out_dir):
        stage_home = out_parent if os.path.isdir(out_parent) else out_dir
    else:
        stage_home = _existing_ancestor(out_parent)
    try:
        staging = tempfile.mkdtemp(prefix=".paperarena-staging-", dir=stage_home)
    except OSError as exc:
        raise PanelProblem("cannot prepare a staging folder beside --out %s: %s" % (out_dir, exc))
    created_parents: List[str] = []
    moved: List[str] = []
    try:
        result = build(list_path, staging, name)
        check_destination(out_dir, list_path, tapes_dir)          # again, right before anything is moved
        try:
            if not os.path.exists(out_dir):
                p = out_parent
                while not os.path.isdir(p):
                    created_parents.append(p)
                    p = os.path.dirname(p)
                os.makedirs(out_parent, exist_ok=True)
                os.rename(staging, out_dir)                       # one step: absent, then complete
            else:
                for item in OUTPUT_NAMES:                         # run.json last
                    os.rename(os.path.join(staging, item), os.path.join(out_dir, item))
                    moved.append(item)
        except OSError as exc:
            for item in moved:                                    # take back only what this run put there
                target = os.path.join(out_dir, item)
                shutil.rmtree(target) if os.path.isdir(target) else os.remove(target)
            for p in created_parents:
                try:
                    os.rmdir(p)
                except OSError:
                    pass
            raise PanelProblem("could not move the finished results into --out %s: %s" % (out_dir, exc))
        return result
    finally:
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)


# ------------------------------------------------------------------ overview
def _e(x) -> str:
    return html.escape(str(x), quote=True)


def _money(text, signed: bool = False) -> str:
    d = Decimal(str(text))
    d = abs(d) if d == 0 else d
    q = d.quantize(Decimal("0.01"))
    s = "{:,.2f}".format(abs(q))
    if q < 0:
        return "&minus;$" + s
    return ("+$" if signed and q > 0 else "$") + s


def _cls(text) -> str:
    d = Decimal(str(text))
    return "pos" if d > 0 else "neg" if d < 0 else "zero"


_CSS = """
:root{--bg:#fbfaf8;--card:#fff;--ink:#1d1c1a;--muted:#66625c;--line:#e3dfd8;--pos:#126b43;--neg:#a3311f;--note:#f3efe6;--tag:#8a5a00}
@media (prefers-color-scheme:dark){:root{--bg:#171614;--card:#1f1e1b;--ink:#ecebe7;--muted:#a5a199;--line:#35332f;--pos:#6fcf9c;--neg:#f08f7d;--note:#26241f;--tag:#e2b457}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 20px 64px}
h1{font-size:28px;line-height:1.2;margin:0 0 6px;text-wrap:balance}
h2{font-size:19px;margin:40px 0 10px}
p{margin:8px 0;max-width:75ch}
.sub{color:var(--muted);margin:0 0 20px}
.note{background:var(--note);border-left:4px solid var(--tag);padding:12px 16px;border-radius:4px;margin:16px 0}
.note p{margin:4px 0}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:10px;margin:14px 0;padding:0;list-style:none}
.facts li{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:10px 14px}
.facts b{display:block;font-size:13px;font-weight:600;color:var(--muted)}
.scroll{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:6px}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;font-size:14.5px}
th,td{padding:7px 10px;text-align:right;white-space:nowrap;border-bottom:1px solid var(--line)}
th:first-child,td:first-child{text-align:left}
thead th{font-size:13px;color:var(--muted);font-weight:600;vertical-align:bottom}
thead tr.group th{text-align:center;color:var(--ink);border-left:1px solid var(--line)}
tbody tr:last-child td{border-bottom:0}
td.edge,th.edge{border-left:1px solid var(--line)}
td.l,th.l{text-align:left}
.pos{color:var(--pos)}.neg{color:var(--neg)}.zero{color:var(--muted)}
.tag{color:var(--tag);font-weight:700}
.small{font-size:14px;color:var(--muted)}
code{font-family:ui-monospace,Consolas,monospace;font-size:13px;word-break:break-all}
ul.plain{padding-left:20px;max-width:80ch}
"""


def render_overview(doc: dict, info: dict) -> str:
    """Stand-alone HTML from the attribution result (as parsed JSON). No
    scripts, no external files, no timestamps."""
    panel, matches = doc["panel"], doc["matches"]
    n = panel["matches"]
    bench = matches[0]["benchmark"]
    cands = [c for c in attribution.ENTRANT_ORDER if c in panel["per_candidate"]]
    cands += [c for c in sorted(panel["per_candidate"]) if c not in cands]
    entrants = [bench] + cands
    prm = panel["parameters"]
    cash = _money(prm["initial_cash"])
    fee = _money(prm["fee_per_filled_order"])
    sessions = sorted(set(m["evaluation"]["sessions"] for m in matches))
    span = "%d" % sessions[0] if len(sessions) == 1 else "%d to %d" % (sessions[0], sessions[-1])
    tot = {e: sum((Decimal(m["entrants"][e]["net_pnl"]) for m in matches), Decimal(0)) for e in entrants}
    fees = {e: sum((Decimal(m["entrants"][e]["fees"]) for m in matches), Decimal(0)) for e in entrants}
    orders = {e: sum(m["entrants"][e]["orders"] for m in matches) for e in entrants}
    ahead_but_lost = [(m["id"], c) for m in matches for c in cands
                      if Decimal(m["paired"][c]["net_difference"]) > 0 and Decimal(m["entrants"][c]["net_pnl"]) < 0]
    H = ["<!DOCTYPE html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
         '<meta name="viewport" content="width=device-width, initial-scale=1">',
         "<title>PaperArena panel overview: %s</title>" % _e(info["name"]), "<style>%s</style>" % _CSS, "</head>",
         "<body>", "<main>"]
    H.append("<h1>Panel overview: %s</h1>" % _e(info["name"]))
    ms = "match" if n == 1 else "matches"
    acc = "account" if n == 1 else "accounts"
    H.append('<p class="sub">%d %s of simulated paper trading on the price tapes named in the panel list. '
             "Rules %s, engine %s. Simulated fills only; nothing here predicts future results.</p>"
             % (n, ms, _e(matches[0]["rules_version"]), _e(doc["engine_version"])))
    if info.get("synthetic"):
        H.append('<div class="note"><p><b>Synthetic example.</b> The panel list declares these prices as made up. '
                 "They are not market data, so every figure on this page only shows how the tool works.</p></div>")
    if info.get("description"):
        H.append('<p class="sub">Description from the panel list: %s</p>' % _e(info["description"]))
    H.append('<p class="small">The tool reads prices from local files and does not know where they came from. '
             "Whether they are real market history is for whoever supplied the tapes to say.</p>")
    H.append("<h2>Account and fee assumptions</h2>")
    H.append('<ul class="facts">')
    for k, v in (("Benchmark", "%s: buys at the first open and holds to the last close" % _e(bench)),
                 ("Accounts", "Every entrant starts each match with its own %s paper account" % cash),
                 ("Trade size", "At most %d shares per trade, whole shares, long only" % prm["share_cap_per_trade"]),
                 ("Fee", "%s per filled order, buys and sells" % fee),
                 ("Timing", "Decided at each close, filled at the next open; everything is sold at the last close"),
                 ("Sessions", "%d warm-up sessions with no trading, then %s scored sessions per match"
                  % (arena.WARMUP, span))):
        H.append("<li><b>%s</b>%s</li>" % (k, v))
    H.append("</ul>")
    H.append("<h2>Candidates against %s, across the %d %s</h2>" % (_e(bench), n, ms))
    H.append('<div class="note"><p><b>How to read the dollar figures.</b> They are sums over %d separate %s %s, '
             "one per match. They are not the return of one portfolio.</p>"
             "<p>A positive difference means the candidate ended that match ahead of %s. It can still have lost "
             "money. %s</p></div>"
             % (n, cash, acc, _e(bench),
                ("In this panel that happened %d time%s; the cells are marked below." % (
                    len(ahead_but_lost), "" if len(ahead_but_lost) == 1 else "s")) if ahead_but_lost
                else "It did not happen in this panel."))
    H.append('<div class="scroll"><table><thead><tr><th>Candidate</th><th>Wins</th><th>Ties</th><th>Losses</th>'
             "<th>Sum after fees</th><th>Mean per match</th><th>Median</th>"
             "<th>Sum before fees</th><th>Extra orders</th><th>Extra fees</th></tr></thead><tbody>")
    for c in cands:
        p = panel["per_candidate"][c]
        H.append('<tr><td>%s</td><td>%d</td><td>%d</td><td>%d</td><td class="%s">%s</td><td class="%s">%s</td>'
                 '<td class="%s">%s</td><td class="%s">%s</td><td>%+d</td><td>%s</td></tr>' % (
                     _e(c), p["wins"], p["ties"], p["losses"],
                     _cls(p["sum_net_difference"]), _money(p["sum_net_difference"], True),
                     _cls(p["mean_net_difference"]), _money(p["mean_net_difference"], True),
                     _cls(p["median_net_difference"]), _money(p["median_net_difference"], True),
                     _cls(p["sum_gross_difference"]), _money(p["sum_gross_difference"], True),
                     p["sum_extra_orders"], _money(p["sum_incremental_fees"], True)))
    H.append("</tbody></table></div>")
    H.append('<p class="small">Wins, ties and losses compare ending equity with %s after fees, match by match. '
             "The dollar columns are the candidate minus %s. Sum after fees = sum before fees minus extra fees, on the "
             "fills that were recorded. Extra orders are filled orders beyond the benchmark's.</p>"
             % (_e(bench), _e(bench)))
    H.append("<h2>Profit or loss of every entrant</h2>")
    H.append('<div class="scroll"><table><thead><tr><th>Entrant</th><th>Sum of profit or loss after fees, %d %s</th>'
             "<th>Fees paid</th><th>Filled orders</th></tr></thead><tbody>" % (n, acc))
    for e in entrants:
        H.append('<tr><td>%s%s</td><td class="%s">%s</td><td>%s</td><td>%d</td></tr>' % (
            _e(e), " (benchmark)" if e == bench else "", _cls(tot[e]), _money(tot[e], True), _money(fees[e]), orders[e]))
    H.append("</tbody></table></div>")
    H.append("<h2>Every match</h2>")
    H.append('<p class="small">P&amp;L is the account\'s profit or loss after fees. Diff. is the candidate minus %s '
             "in the same match: above zero is a win, zero a tie, below zero a loss.%s</p>" % (
                 _e(bench), " &dagger; marks a candidate that finished ahead of the benchmark but still lost money."
                 if ahead_but_lost else ""))
    H.append('<div class="scroll"><table><thead><tr class="group"><th></th><th></th>'
             '<th>%s</th>%s</tr><tr><th>Match</th><th class="l">Scored sessions</th><th class="edge">P&amp;L</th>%s'
             "</tr></thead><tbody>" % (
                 _e(bench), "".join('<th colspan="2">%s</th>' % _e(c) for c in cands),
                 "".join('<th class="edge">P&amp;L</th><th>Diff.</th>' for _ in cands)))
    for m in matches:
        ev = m["evaluation"]
        row = ['<td>%s</td><td class="l">%s to %s</td>' % (_e(m["id"]), _e(ev["first_session"]), _e(ev["last_session"]))]
        b = m["entrants"][bench]["net_pnl"]
        row.append('<td class="edge %s">%s</td>' % (_cls(b), _money(b, True)))
        for c in cands:
            pnl, pr = m["entrants"][c]["net_pnl"], m["paired"][c]
            tag = ' <span class="tag" title="ahead of the benchmark, but lost money">&dagger;</span>' \
                if (m["id"], c) in ahead_but_lost else ""
            row.append('<td class="edge %s">%s</td><td class="%s">%s%s</td>' % (
                _cls(pnl), _money(pnl, True), _cls(pr["net_difference"]), _money(pr["net_difference"], True), tag))
        H.append("<tr>%s</tr>" % "".join(row))
    H.append("</tbody></table></div>")
    H.append("<h2>What was checked</h2>")
    H.append('<ul class="plain"><li>Only the panel list <code>%s</code> (SHA-256 <code>%s</code>) and the tapes it '
             "names were read. Every tape's SHA-256 equals the panel list.</li>"
             "<li>Every listed match is included (%d). None was dropped, and no match is counted twice.</li>"
             "<li>Every account's ledger reconciles: starting cash plus the recorded fills gives the reported equity.</li>"
             "<li>Every report was run a second time from its tape and gave the same bytes.</li>"
             "<li>The files beside this page are listed with their SHA-256 in <code>run.json</code>. The figures on "
             "this page come from <code>attribution.json</code>; each match's decisions and fills are in "
             "<code>results/</code>.</li></ul>" % (_e(info["list_file"]), _e(info["list_sha256"]), n))
    H.append("<h2>Limits</h2>")
    H.append('<ul class="plain"><li>These are simulated fills at each tape&#39;s opening and closing prices. No dividends, '
             "slippage, interest or taxes, and no check that the shares could really be traded at those prices.</li>"
             "<li>The rules, account size, share cap and fee are fixed. This run chose nothing.</li>"
             "<li>Matches that cover the same dates share market conditions, so they are not independent trials. "
             "The counts and sums describe this panel only.</li>"
             "<li>Each panel stands on its own. Do not add this page's figures to another panel's.</li>"
             "<li>Results on a chosen set of tapes say nothing reliable about future results.</li></ul>")
    H += ["</main>", "</body>", "</html>"]
    return "\n".join(H) + "\n"


# ----------------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m paperarena.panel",
        description="Run every match of a panel list with the frozen arena-1 rules, audit the results and write "
                    "reports, the fee attribution and an overview page into a new folder. Offline.")
    ap.add_argument("panel_list", help="panel list JSON (like panel/inputs.json); "
                                       "tapes are found relative to its folder")
    ap.add_argument("--out", required=True, metavar="FOLDER", help="destination folder (new, or holding none of: %s)"
                                                                   % ", ".join(OUTPUT_NAMES))
    ap.add_argument("--name", help="panel name shown in the overview (default: the panel list's folder name)")
    args = ap.parse_args(argv)
    try:
        result = run_panel(args.panel_list, args.out, args.name)
    except PanelProblem as exc:
        for line in exc.lines:
            print(("error: " if line is exc.lines[0] else "") + line, file=sys.stderr)
        print("No result was produced. Exit status 1.", file=sys.stderr)
        return 1
    panel = result["audit"]["panel"]
    bench = result["audit"]["matches"][0]["benchmark"]
    print("PaperArena panel %s: %d match%s run, audited and replayed (rules %s, engine %s)" % (
        result["info"]["name"], panel["matches"], "" if panel["matches"] == 1 else "es", arena.RULES_VERSION,
        __version__))
    print("each entrant: $%s per match, at most %d shares per trade, $%s per filled order" % (
        arena.DEFAULT_CASH, arena.DEFAULT_CAP, arena.DEFAULT_FEE))
    print("%-12s %5s %5s %7s %16s %14s" % ("vs " + bench, "wins", "ties", "losses", "sum after fees", "mean / match"))
    for c in [c for c in attribution.ENTRANT_ORDER if c in panel["per_candidate"]]:
        p = panel["per_candidate"][c]
        print("%-12s %5d %5d %7d %16s %14s" % (c, p["wins"], p["ties"], p["losses"], p["sum_net_difference"],
                                              format(Decimal(p["mean_net_difference"]).quantize(Decimal("0.01")), "f")))
    print("(dollar sums over %d separate account%s, not a portfolio return)" % (
        panel["matches"], "" if panel["matches"] == 1 else "s"))
    out = os.path.abspath(args.out)
    print("wrote %s" % out)
    for item in ("results" + os.sep + "<id>.json (one per match: %d)" % panel["matches"], "attribution.json", "overview.html",
                 "run.json"):
        print("  " + item)
    print("open %s in a browser for the overview" % os.path.join(out, "overview.html"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

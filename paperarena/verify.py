"""Check a saved panel run against the price files it was made from. Read-only.

After installation:

    python -m paperarena.verify PANEL_LIST RUN_FOLDER

PANEL_LIST is the panel list (inputs.json) the run was made from; its tapes
are found relative to it. RUN_FOLDER is the folder python -m paperarena.panel wrote:
results/, attribution.json, overview.html and run.json (the receipt).

Nothing in PANEL_LIST's folder or RUN_FOLDER is created, changed or deleted.
The replay is built in the system's temporary folder and removed afterwards.
No network, and no reference to any other saved run or archive.

Five checks, each reported separately:
  1. Receipt       run.json exists, is a complete PaperArena receipt, and was
                   made by the installed engine and rules.
  2. Saved files   every file the receipt lists is present with the recorded
                   size and SHA-256, and results/ holds no other .json file.
  3. Inputs        the panel list and every tape are the ones the receipt
                   records (name and SHA-256), and the match set is complete.
  4. Money         every match and the fee attribution are replayed from the
                   tapes; reports and attribution must equal the saved bytes.
  5. Presentation  the overview page and the receipt are regenerated with the
                   receipt's own panel name and compared with the saved ones.

Exit status (the worst finding decides):
  0  verified: receipt, saved files, inputs, money and presentation all match
  1  could not verify: unsupported engine version, or an unexpected error
  2  bad usage (wrong arguments)
  3  presentation only: money reproduced and the saved files match their
     receipt, but the overview or descriptive receipt text differs on replay
  4  inputs differ: the panel list or a tape is not the one the receipt records
  5  saved run damaged: the receipt is invalid, a saved file is missing or
     no longer matches its own receipt, or results/ holds .json match files
     the receipt does not list (other notes there, and anything outside
     results/, are allowed)
  6  money not reproduced: a replayed report or the fee attribution differs
     from the saved one although the saved files match their receipt
  7  incomplete: no run.json, so the folder is not a finished run

A replay proves that these files, these rules and this engine give these
numbers again. It cannot prove that the prices are real or accurate, that
they were available or tradable at the time, or anything about the future.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from typing import Dict, List, Optional

from . import __version__, arena, attribution, panel

VERIFIED, CANNOT, USAGE, PRESENTATION, INPUTS, DAMAGED, MONEY, INCOMPLETE = 0, 1, 2, 3, 4, 5, 6, 7
SEVERITY = [INCOMPLETE, DAMAGED, CANNOT, INPUTS, MONEY, PRESENTATION, VERIFIED]       # worst first
VERDICTS = {
    VERIFIED: "VERIFIED. The receipt, saved files, inputs, financial results and overview all match.",
    CANNOT: "COULD NOT VERIFY. See the reason above.",
    PRESENTATION: "PRESENTATION ONLY. The financial results reproduced and the saved files match their receipt, "
                  "but the overview or descriptive receipt text differs from what this version writes.",
    INPUTS: "INPUTS DIFFER. The panel list or a tape is not the one this run's receipt records.",
    DAMAGED: "SAVED RUN DAMAGED. The receipt is invalid, a saved file is missing or does not match its receipt, "
             "or results/ holds match files the receipt does not list.",
    MONEY: "MONEY NOT REPRODUCED. A replayed financial result differs from the saved one.",
    INCOMPLETE: "INCOMPLETE. There is no run.json, so this folder cannot be verified as a finished run.",
}
CANNOT_PROVE = [
    "that the prices in the tapes are real, accurate or adjusted correctly",
    "that those prices were available or tradable at the time, or that any order could have been filled",
    "that the tapes or dates were chosen before the results were known",
    "anything about future returns",
]
STEPS = ("receipt", "saved files", "inputs", "money", "presentation")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _n(n: int, one: str, many: str = "") -> str:
    return "%d %s" % (n, one if n == 1 else (many or one + "s"))


def _read(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


class Report:
    def __init__(self):
        self.steps: Dict[str, dict] = {s: {"status": "not checked", "lines": []} for s in STEPS}
        self.codes: List[int] = []
        self.unlisted: List[str] = []           # .json files in results/ that the receipt does not list
        self.listed_ok: Optional[bool] = None   # every file the receipt lists has its recorded size and SHA-256

    def ok(self, step: str, line: str):
        st = self.steps[step]
        if st["status"] == "not checked":
            st["status"] = "ok"
        st["lines"].append("ok: " + line)

    def bad(self, step: str, code: int, line: str):
        self.steps[step]["status"] = "PROBLEM"
        self.steps[step]["lines"].append("PROBLEM: " + line)
        self.codes.append(code)

    def skip(self, step: str, line: str):
        st = self.steps[step]
        if st["status"] == "not checked":
            st["status"] = "not checked"
        st["lines"].append("not checked: " + line)

    def exit_code(self) -> int:
        for c in SEVERITY:
            if c in self.codes:
                return c
        return VERIFIED


def check_receipt(run_dir: str, rep: Report) -> Optional[dict]:
    path = os.path.join(run_dir, "run.json")
    if not os.path.isfile(path):
        leftovers = [n for n in ("results", "attribution.json", "overview.html") if os.path.exists(os.path.join(run_dir, n))]
        rep.bad("receipt", INCOMPLETE, "run.json is absent. It is written last, so a folder without it is an "
                "unfinished or interrupted run%s." % (" (found: %s)" % ", ".join(leftovers) if leftovers else ""))
        return None
    data = _read(path)
    try:
        rec = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, AttributeError) as exc:
        rep.bad("receipt", DAMAGED, "run.json is not readable JSON (%s)" % exc)
        return None
    problems = []
    if not isinstance(rec, dict):
        problems.append("it is not a JSON object")
    else:
        if rec.get("schema") != panel.SCHEMA:
            problems.append("schema is %r, expected %r" % (rec.get("schema"), panel.SCHEMA))
        if rec.get("status") != "complete":
            problems.append("status is %r, expected 'complete'" % (rec.get("status"),))
        if not isinstance(rec.get("panel"), str) or not rec.get("panel"):
            problems.append("panel name is missing")
        pl = rec.get("panel_list")
        if not isinstance(pl, dict) or not isinstance(pl.get("file_name"), str) or not isinstance(pl.get("sha256"), str):
            problems.append("panel_list (file_name, sha256) is missing")
        ms = rec.get("matches")
        if not isinstance(ms, list) or not ms or any(
                not isinstance(m, dict) or any(not isinstance(m.get(k), str) for k in
                                               ("id", "symbol", "holdout_start", "tape_file", "tape_sha256", "report"))
                for m in ms):
            problems.append("matches list is missing or malformed")
        fs = rec.get("files")
        if not isinstance(fs, dict) or not fs or any(
                not isinstance(v, dict) or not isinstance(v.get("sha256"), str) or not isinstance(v.get("bytes"), int)
                for v in fs.values()):
            problems.append("files list is missing or malformed")
        elif isinstance(ms, list) and not problems:
            need = set(m["report"] for m in ms) | {"attribution.json", "overview.html"}
            if set(fs) != need:
                problems.append("files list does not cover exactly the match reports, attribution.json and "
                                "overview.html (missing %s, unexpected %s)" % (
                                    sorted(need - set(fs)) or "none", sorted(set(fs) - need) or "none"))
            if len(set(m["id"] for m in ms)) != len(ms) or any(m["report"] != "results/%s.json" % m["id"] for m in ms):
                problems.append("match ids are repeated or do not name their report files")
    if problems:
        for p in problems:
            rep.bad("receipt", DAMAGED, "run.json is not a valid receipt: " + p)
        return None
    rep.ok("receipt", "run.json is a complete receipt for panel %r: %s, engine %s, rules %s" % (
        rec["panel"], _n(len(rec["matches"]), "match", "matches"), rec.get("engine_version"), rec.get("rules_version")))
    if (rec.get("engine_version"), rec.get("rules_version"), rec.get("arena_schema"), rec.get("attribution_method")) != \
            (__version__, arena.RULES_VERSION, arena.SCHEMA, attribution.METHOD):
        rep.bad("receipt", CANNOT, "the run was made by engine %s, rules %s (%s, %s); this installation is engine %s, "
                "rules %s (%s, %s) and cannot replay it" % (
                    rec.get("engine_version"), rec.get("rules_version"), rec.get("arena_schema"),
                    rec.get("attribution_method"), __version__, arena.RULES_VERSION, arena.SCHEMA, attribution.METHOD))
    return rec


def check_saved_files(run_dir: str, rec: dict, rep: Report) -> Dict[str, Optional[bytes]]:
    saved = {}
    for rel in sorted(rec["files"]):
        meta = rec["files"][rel]
        data = _read(os.path.join(run_dir, *rel.split("/")))
        saved[rel] = data
        kind = "the overview page" if rel == "overview.html" else "a financial result"
        if data is None:
            rep.bad("saved files", DAMAGED, "%s is missing (%s listed in the receipt)" % (rel, kind))
        elif len(data) != meta["bytes"] or _sha(data) != meta["sha256"]:
            rep.bad("saved files", DAMAGED, "%s (%s) no longer matches its receipt: %d bytes, sha256 %s; the receipt "
                    "records %d bytes, sha256 %s" % (rel, kind, len(data), _sha(data), meta["bytes"], meta["sha256"]))
    good = sum(1 for rel, d in saved.items() if d is not None and _sha(d) == rec["files"][rel]["sha256"])
    rep.listed_ok = good == len(saved)
    if good == len(saved):
        rep.ok("saved files", "%s listed in the receipt: all present with the recorded size and SHA-256" % _n(good, "file"))
    else:
        rep.steps["saved files"]["lines"].append("%d of %d listed files match the receipt" % (good, len(saved)))
    results = os.path.join(run_dir, "results")
    if os.path.isdir(results):
        listed = set(r.split("/", 1)[1].casefold() for r in rec["files"] if r.startswith("results/"))
        extra = sorted(n for n in os.listdir(results) if n.casefold() not in listed)
        reports = [n for n in extra if n.casefold().endswith(".json")]
        notes = [n for n in extra if n not in reports]
        if reports:
            rep.unlisted = reports
            rep.bad("saved files", DAMAGED, "results/ holds %s the receipt does not list: %s. The run recorded %s, "
                    "so anything that reads every report in this folder would count results that are not part of "
                    "the run. Nothing was changed; move the unlisted %s out of results/ to verify this run." % (
                        _n(len(reports), "match file (.json)", "match files (.json)"), ", ".join(reports),
                        _n(len(listed), "match report"), "file" if len(reports) == 1 else "files"))
        if notes:
            rep.steps["saved files"]["lines"].append(
                "note: results/ also holds %s that %s not .json match files and not part of this run (%s)" % (
                    _n(len(notes), "other item"), "is" if len(notes) == 1 else "are", ", ".join(notes)))
    return saved


def check_inputs(list_path: str, rec: dict, rep: Report) -> bool:
    """Identity of the supplied panel list and tapes against the receipt."""
    data = _read(list_path)
    if data is None:
        rep.bad("inputs", INPUTS, "panel list %s cannot be read" % list_path)
        return False
    same = True
    want = rec["panel_list"]
    if _sha(data) != want["sha256"]:
        same = False
        rep.bad("inputs", INPUTS, "the panel list has changed: sha256 %s, the receipt records %s" % (_sha(data), want["sha256"]))
    else:
        rep.ok("inputs", "panel list %s has the SHA-256 the receipt records" % os.path.basename(list_path))
    try:
        spec = json.loads(data.decode("utf-8"))
        entries = spec["matches"]
        by_id = {e["id"]: e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)}
    except (ValueError, UnicodeDecodeError, KeyError, TypeError):
        rep.bad("inputs", INPUTS, "the panel list is not readable as a panel list")
        return False
    receipt_ids = [m["id"] for m in rec["matches"]]
    missing, extra = sorted(set(receipt_ids) - set(by_id)), sorted(set(by_id) - set(receipt_ids))
    if missing or extra or len(entries) != len(receipt_ids):
        same = False
        rep.bad("inputs", INPUTS, "the match set differs from the receipt: not in the panel list %s; not in the "
                "receipt %s" % (missing or "none", extra or "none"))
    else:
        rep.ok("inputs", "the panel list names exactly the %s of the receipt" % _n(len(receipt_ids), "match", "matches"))
    base = os.path.dirname(os.path.abspath(list_path))
    tapes_ok = 0
    for m in rec["matches"]:
        e = by_id.get(m["id"])
        if e is None or not isinstance(e.get("csv"), str):
            continue
        rel = e["csv"].replace("\\", "/")
        if attribution._basename(rel) != m["tape_file"]:
            same = False
            rep.bad("inputs", INPUTS, "%s: the panel list names tape %s, the receipt records %s" % (m["id"], rel, m["tape_file"]))
            continue
        tape = _read(os.path.join(base, *rel.split("/")))
        if tape is None:
            same = False
            rep.bad("inputs", INPUTS, "%s: tape %s is missing" % (m["id"], rel))
        elif _sha(tape) != m["tape_sha256"]:
            same = False
            rep.bad("inputs", INPUTS, "%s: market-data file %s has changed: sha256 %s, the receipt records %s"
                    % (m["id"], rel, _sha(tape), m["tape_sha256"]))
        elif (e.get("symbol"), e.get("holdout_start")) != (m["symbol"], m["holdout_start"]):
            same = False
            rep.bad("inputs", INPUTS, "%s: symbol or first scored date differs from the receipt" % m["id"])
        else:
            tapes_ok += 1
    if tapes_ok == len(rec["matches"]):
        rep.ok("inputs", "%s checked: all present with the SHA-256, symbol and start date the receipt records" % _n(tapes_ok, "tape"))
    return same


def _inside(path: str, folder: str) -> bool:
    p, f = os.path.realpath(path), os.path.realpath(folder)
    return os.path.normcase(p) == os.path.normcase(f) or os.path.normcase(p).startswith(os.path.normcase(f).rstrip("\\/") + os.sep)


def replay(list_path: str, run_dir: str, rec: dict, saved: Dict[str, Optional[bytes]], inputs_same: bool,
           rep: Report) -> None:
    """Rebuild the whole run in the system temp folder and compare."""
    tmp = tempfile.mkdtemp(prefix="paperarena-verify-")
    try:
        if _inside(tmp, run_dir) or _inside(tmp, os.path.dirname(os.path.abspath(list_path))):
            rep.bad("money", CANNOT, "the system temporary folder is inside the inputs or the saved run; "
                    "nothing was replayed so that nothing there is touched")
            return
        try:
            panel.build(list_path, tmp, rec["panel"])
        except panel.PanelProblem as exc:
            rep.bad("money", INPUTS if not inputs_same else MONEY,
                    "the matches could not be replayed from these inputs: " + " ".join(l.strip() for l in exc.lines))
            rep.skip("presentation", "nothing to compare without a replay")
            return
        fresh = {}
        for base, _, names in os.walk(tmp):
            for n in names:
                rel = os.path.relpath(os.path.join(base, n), tmp).replace(os.sep, "/")
                fresh[rel] = _read(os.path.join(base, n))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    money = sorted(r for r in rec["files"] if r != "overview.html")
    differ = [r for r in money if saved.get(r) is not None and fresh.get(r) != saved[r]]
    absent = [r for r in money if saved.get(r) is None]
    unreplayed = [r for r in money if r not in fresh]
    code = MONEY if inputs_same else INPUTS
    for r in differ:
        what = "the fee attribution" if r == "attribution.json" else "the match report"
        rep.bad("money", code, "%s %s differs from the replay (saved sha256 %s, replay %s)%s" % (
            what, r, _sha(saved[r]), _sha(fresh[r]) if fresh.get(r) is not None else "none",
            "" if inputs_same else ", as expected when the inputs are not the recorded ones"))
    for r in unreplayed:
        if r not in differ:
            rep.bad("money", code, "%s is in the receipt but the replay did not produce it" % r)
    if not differ and not unreplayed:
        n = len(money) - len(absent)
        if absent:
            rep.steps["money"]["status"] = "partly checked"
            rep.steps["money"]["lines"].append("%d saved financial files equal the replay byte for byte; %s could not "
                                               "be compared because the saved file is missing" % (n, ", ".join(absent)))
        else:
            rep.ok("money", "%s and the fee attribution equal the replay byte for byte "
                   "(every decision, fill, fee, daily equity and ranking)" % _n(len(money) - 1, "match report"))
    # presentation: overview bytes, then the receipt field by field
    ov = saved.get("overview.html")
    pres_ok = True
    if ov is None:
        pres_ok = False
        rep.skip("presentation", "the saved overview is missing, so it could not be compared")
    elif ov != fresh["overview.html"]:
        pres_ok = False
        described = [t for t in [rec["panel_list"]["sha256"]] + [m["id"] for m in rec["matches"]]
                     if t.encode("utf-8") not in ov]
        rep.bad("presentation", PRESENTATION, "overview.html differs from what this version writes for the same run "
                "(saved sha256 %s, replay %s). %s" % (
                    _sha(ov), _sha(fresh["overview.html"]),
                    "It still names the panel list digest and every match, so it looks like the page of an earlier "
                    "renderer or different wording, not different money." if not described else
                    "It does not mention: %s." % ", ".join(described[:5])))
    new = json.loads(fresh["run.json"].decode("utf-8"))
    hard = ["schema", "status", "panel", "engine_version", "rules_version", "arena_schema", "attribution_method",
            "parameters", "matches"]
    for k in hard:
        if rec.get(k) != new.get(k):
            pres_ok = False
            rep.bad("presentation", DAMAGED if inputs_same else INPUTS,
                    "the receipt's %r does not describe this run: saved %s, replay %s" % (
                        k, json.dumps(rec.get(k), sort_keys=True)[:200], json.dumps(new.get(k), sort_keys=True)[:200]))
    for k in sorted(set(rec) | set(new)):
        if k in hard or k == "files":
            continue
        if k == "panel_list":
            a, b = dict(rec.get(k) or {}), dict(new.get(k) or {})
            a.pop("sha256", None), b.pop("sha256", None)                 # identity was checked under inputs
            if a != b:
                pres_ok = False
                rep.bad("presentation", PRESENTATION, "the receipt's descriptive panel-list fields differ from what this "
                        "version writes: saved %s, replay %s" % (json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True)))
        elif rec.get(k) != new.get(k):
            pres_ok = False
            rep.bad("presentation", PRESENTATION, "the receipt's descriptive field %r differs from what this version "
                    "writes" % k)
    if pres_ok:
        rep.ok("presentation", "overview.html equals a fresh render with the receipt's panel name %r, and the "
               "receipt equals a fresh receipt" % rec["panel"])


def verify(list_path: str, run_dir: str) -> Report:
    rep = Report()
    if not os.path.isdir(run_dir):
        rep.bad("receipt", INCOMPLETE if not os.path.exists(run_dir) else DAMAGED,
                "run folder %s %s" % (run_dir, "does not exist" if not os.path.exists(run_dir) else "is not a folder"))
        return rep
    rec = check_receipt(run_dir, rep)
    if rec is None:
        for s in STEPS[1:]:
            rep.skip(s, "there is no valid receipt to check against")
        return rep
    saved = check_saved_files(run_dir, rec, rep)
    inputs_same = check_inputs(list_path, rec, rep)
    if CANNOT in rep.codes:
        rep.skip("money", "this installation cannot replay that engine version")
        rep.skip("presentation", "this installation cannot replay that engine version")
        return rep
    replay(list_path, run_dir, rec, saved, inputs_same, rep)
    return rep


def render(rep: Report, list_path: str, run_dir: str) -> str:
    code = rep.exit_code()
    L = ["PaperArena saved-run verification (engine %s, rules %s). Read-only." % (__version__, arena.RULES_VERSION),
         "panel list: %s" % os.path.abspath(list_path), "run folder: %s" % os.path.abspath(run_dir), ""]
    titles = {"receipt": "1. Receipt (run.json)", "saved files": "2. Saved files against their receipt",
              "inputs": "3. Panel list and tapes against the receipt", "money": "4. Money: replay from the tapes",
              "presentation": "5. Presentation: overview page and receipt text"}
    for s in STEPS:
        st = rep.steps[s]
        L.append("%s: %s" % (titles[s], st["status"]))
        L += ["   " + line for line in st["lines"]]
    L.append("")
    money = rep.steps["money"]["status"]
    L.append("Financial results reproduced: %s" % (
        "yes" if money == "ok" else "NO" if money == "PROBLEM" else
        "only the saved files that are present (see step 4)" if money == "partly checked" else "not checked"))
    L.append("Saved files match their receipt: %s" % (
        "not checked" if rep.listed_ok is None else "NO" if not rep.listed_ok else
        "yes" if not rep.unlisted else "yes for the files the receipt lists"))
    if rep.listed_ok is not None:
        L.append("Unlisted match files in results: %s" % (
            "none" if not rep.unlisted else "%d (%s)" % (len(rep.unlisted), ", ".join(rep.unlisted))))
    pres = rep.steps["presentation"]["status"]
    L.append("Displayed report matched: %s" % ("yes" if pres == "ok" else "NO" if pres == "PROBLEM" else "not checked"))
    L.append("")
    L.append("Verdict: " + VERDICTS[code])
    L.append("Exit status %d." % code)
    L.append("")
    L.append("A deterministic replay cannot prove:")
    L += ["  - " + x for x in CANNOT_PROVE]
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m paperarena.verify",
        description="Read-only check of a saved PaperArena panel run against its panel list and tapes. Offline.",
        epilog="Exit status: 0 verified; 1 could not verify; 2 bad usage; 3 presentation only; 4 inputs differ; "
               "5 saved run damaged; 6 money not reproduced; 7 incomplete (no run.json).")
    ap.add_argument("panel_list", help="the panel list (inputs.json) the run was made from")
    ap.add_argument("run_folder", help="the folder python -m paperarena.panel wrote (holds run.json)")
    ap.add_argument("--json", action="store_true", help="print the findings as JSON instead of text")
    args = ap.parse_args(argv)
    try:
        rep = verify(args.panel_list, args.run_folder)
    except Exception as exc:                                    # read-only tool: report, never half-act
        print("error: could not verify: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        print("Exit status %d." % CANNOT, file=sys.stderr)
        return CANNOT
    code = rep.exit_code()
    if args.json:
        doc = {"schema": "paperarena.verify.report/1", "exit_status": code, "verdict": VERDICTS[code],
               "unlisted_match_files": rep.unlisted,
               "steps": rep.steps, "cannot_prove": CANNOT_PROVE}
        sys.stdout.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    else:
        sys.stdout.write(render(rep, args.panel_list, args.run_folder))
    return code


if __name__ == "__main__":
    sys.exit(main())

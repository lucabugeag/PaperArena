"""The plan file of the plan-before-prices workflow: writing it, reading it, and applying it at preparation.

This module has no access to the engine, to price arithmetic or to results. It
knows the arena-1 entrants and settings as plain constants (checked against the
engine in the tests, not imported), so writing a plan opens nothing but the two
new files it writes. See paperarena/plan.py for the workflow and its limits.
Standard library only.
"""
import datetime
import hashlib
import json
import os
import re
from typing import Dict, List, Optional, Tuple

SCHEMA = "paperarena.plan/1"
BENCHMARK = "buy_and_hold"
CANDIDATES = ["momentum1", "sma5", "breakout10"]     # checked against the engine in the tests, not imported
RULES_VERSION = "arena-1"
PARAMETERS = {"initial_cash": "10000", "share_cap_per_trade": 10, "fee_per_filled_order": "1", "warmup_sessions": 11}
_SYMBOL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_RESERVED = {"con", "prn", "aux", "nul"} | {"com%d" % i for i in range(1, 10)} | {"lpt%d" % i for i in range(1, 10)}
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_HEX = re.compile(r"^[0-9a-f]{64}$")
_STAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}:[0-9]{2}$")
STATISTIC = ("Equal-weight mean, over the planned stocks, of the primary candidate's net profit after fees minus "
             "buy_and_hold's net profit after fees in the same match, in dollars per match. One match per stock; "
             "every stock counts once.")
TIMING = ("A target is computed at a close from closes up to that close and can only fill at the next open. "
          "Everything still held is sold at the last scored close.")
PERIOD = "One uninterrupted scored period per stock, from scored_start to scored_end inclusive, the same for every stock."
PLAN_LIMITS = [
    "This file and its creation time were written by the user's own computer. They are not a trusted timestamp "
    "and do not show that nobody had seen the prices.",
    "A copy of this file's SHA-256 digest kept somewhere else before the run can later show that the plan is "
    "unchanged relative to that copy, and nothing more.",
    "No price file was opened, no backtest was run and no result was read when this plan was written.",
    "Paper simulation on historical prices. It is not evidence of future returns.",
]


class PlanProblem(Exception):
    def __init__(self, lines):
        self.lines = [lines] if isinstance(lines, str) else list(lines)
        super().__init__("\n".join(self.lines))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _n(n: int, one: str, many: str = "") -> str:
    return "%d %s" % (n, one if n == 1 else (many or one + "s"))


def _valid_date(text) -> bool:
    if not isinstance(text, str) or not _DATE.match(text):
        return False
    try:
        datetime.date(int(text[:4]), int(text[5:7]), int(text[8:]))
    except ValueError:
        return False
    return True


def _key(symbol: str):
    return (symbol.casefold(), symbol)


# ------------------------------------------------------------------ the plan
def check_choices(symbols, start, end, candidate, question) -> List[str]:
    """Validate the user's choices and return the symbols in the plan's fixed order."""
    problems = []
    if not isinstance(symbols, list) or not symbols:
        problems.append("at least one symbol is needed")
        symbols = []
    seen: Dict[str, str] = {}
    for s in symbols:
        if not isinstance(s, str) or not _SYMBOL.match(s) or s.endswith(".") or s.split(".")[0].lower() in _RESERVED:
            problems.append("symbol %r cannot be used: a symbol is also a price file name, so it may use letters, "
                            "digits, '.', '_' and '-' only and must start with a letter or digit" % (s,))
            continue
        if s.casefold() in seen:
            problems.append("symbol %s is listed twice" % s if seen[s.casefold()] == s else
                            "symbols %s and %s differ only in letter case; they would be the same price file"
                            % (seen[s.casefold()], s))
            continue
        seen[s.casefold()] = s
    for label, day in (("start", start), ("end", end)):
        if not _valid_date(day):
            problems.append("%s %r is not a real YYYY-MM-DD date" % (label, day))
    if not problems and start > end:
        problems.append("start %s is after end %s" % (start, end))
    if candidate == BENCHMARK:
        problems.append("%s is the benchmark; the primary candidate must be one of: %s"
                        % (BENCHMARK, ", ".join(CANDIDATES)))
    elif candidate not in CANDIDATES:
        problems.append("primary candidate %r is not an arena-1 candidate; choose one of: %s"
                        % (candidate, ", ".join(CANDIDATES)))
    if not isinstance(question, str) or not question.strip() or len(question) > 500 or "\n" in question \
            or "\r" in question:
        problems.append("the question must be one line of 1 to 500 characters")
    if problems:
        raise PlanProblem(problems)
    return sorted(symbols, key=_key)


def plan_bytes(symbols, start, end, candidate, question, created_local) -> bytes:
    """The exact plan file for these choices. Symbols are written in a fixed order, so the order they were
    typed in does not matter."""
    ordered = check_choices(symbols, start, end, candidate, question)
    if not isinstance(created_local, str) or not _STAMP.match(created_local):
        raise PlanProblem("the creation time %r is not a local time with a UTC offset" % (created_local,))
    doc = {
        "schema": SCHEMA,
        "question": question,
        "symbols": ordered,
        "scored_start": start,
        "scored_end": end,
        "primary_candidate": candidate,
        "benchmark": BENCHMARK,
        "other_candidates_kept_as_secondary": [c for c in CANDIDATES if c != candidate],
        "primary_statistic": STATISTIC,
        "scored_period": PERIOD,
        "rules_version": RULES_VERSION,
        "parameters": dict(PARAMETERS),
        "timing": TIMING,
        "created_local": created_local,
        "limits": PLAN_LIMITS,
    }
    return (json.dumps(doc, indent=2, ensure_ascii=True) + "\n").encode("ascii")


def parse_plan(data: bytes, name: str = "the plan") -> dict:
    """Read a plan and require it to be exactly what this version writes for its own choices, so no field can be
    quietly different from the arena's. Returns the parsed plan."""
    try:
        doc = json.loads(data.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise PlanProblem("%s is not a plan file written by python -m paperarena.plan (it is not ASCII JSON)" % name)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise PlanProblem("%s is not a plan file written by python -m paperarena.plan (schema %s expected)" % (name, SCHEMA))
    try:
        again = plan_bytes(doc.get("symbols"), doc.get("scored_start"), doc.get("scored_end"),
                           doc.get("primary_candidate"), doc.get("question"), doc.get("created_local"))
    except PlanProblem as exc:
        raise PlanProblem(["%s is not a valid plan:" % name] + ["  " + line for line in exc.lines])
    if again != data:
        raise PlanProblem("%s is not exactly what python -m paperarena.plan writes for its symbols, dates, candidate and "
                          "question under %s (a field, the symbol order or the layout was changed); write a new "
                          "plan instead of editing one" % (name, RULES_VERSION))
    return doc


def read_plan(path: str) -> Tuple[bytes, dict]:
    name = os.path.basename(path)
    if not os.path.isfile(path):
        raise PlanProblem("plan %s not found" % path)
    try:
        with open(path, "rb") as f:
            data = f.read()                                      # read once: the digest is of exactly these bytes
    except OSError as exc:
        raise PlanProblem("plan %s cannot be read (%s)" % (name, exc))
    return data, parse_plan(data, name)


def clean_digest(text: str) -> str:
    """A digest as the user kept it: 64 hex characters, optionally followed by a file name (sha256sum style)."""
    parts = text.strip().split()
    first = parts[0].lower() if parts else ""
    if not _HEX.match(first):
        raise PlanProblem("the retained digest must be the 64 hexadecimal characters that python -m paperarena.plan new printed")
    return first


def local_now() -> str:
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def new_plan(symbols, start, end, candidate, question, out_path: str, created_local: Optional[str] = None) -> dict:
    """Write the plan and its digest file. Refuses to replace anything. Opens nothing but those two new files."""
    data = plan_bytes(symbols, start, end, candidate, question, created_local or local_now())
    digest = _sha(data)
    out_path = os.path.abspath(out_path)
    side = out_path + ".sha256"
    parent = os.path.dirname(out_path)
    if not os.path.isdir(parent):
        raise PlanProblem("the folder for --out %s does not exist" % out_path)
    for p in (out_path, side):
        if os.path.lexists(p):
            raise PlanProblem("%s already exists and was left as it is; a plan is never replaced. Choose a new name."
                              % p)
    try:
        with open(out_path, "xb") as f:
            f.write(data)
        try:
            with open(side, "xb") as f:
                f.write(("%s  %s\n" % (digest, os.path.basename(out_path))).encode("utf-8"))
        except OSError:
            os.remove(out_path)
            raise
    except OSError as exc:
        raise PlanProblem("could not write the plan: %s" % exc)
    return {"path": out_path, "digest_path": side, "sha256": digest, "plan": json.loads(data.decode("ascii"))}


def describe(doc: dict) -> List[str]:
    p = doc["parameters"]
    return ["question          %s" % doc["question"],
            "stocks            %s: %s" % (len(doc["symbols"]), ", ".join(doc["symbols"])),
            "scored sessions   %s to %s, one uninterrupted period per stock" % (doc["scored_start"], doc["scored_end"]),
            "primary candidate %s against %s (other candidates kept as secondary: %s)"
            % (doc["primary_candidate"], doc["benchmark"], ", ".join(doc["other_candidates_kept_as_secondary"])),
            "primary statistic equal-weight mean after-fee difference per match, in dollars",
            "rules             %s unchanged: $%s per account, at most %d shares per trade, $%s per filled order, "
            "%d warm-up sessions" % (doc["rules_version"], p["initial_cash"], p["share_cap_per_trade"],
                                     p["fee_per_filled_order"], p["warmup_sessions"]),
            "written           %s (this computer's local clock)" % doc["created_local"]]


# ------------------------------------------------------------------ applying the plan at preparation
def sample_problems(doc: dict, found_symbols: List[str], where: str) -> List[str]:
    """Lines naming every planned symbol that is absent and every symbol present that was not planned."""
    planned, found = set(doc["symbols"]), set(found_symbols)
    missing = sorted(planned - found, key=_key)
    extra = sorted(found - planned, key=_key)
    if not missing and not extra:
        return []
    lines = ["%s is not the planned sample (%s planned: %s)" % (where, _n(len(planned), "stock"),
                                                              ", ".join(doc["symbols"]))]
    if missing:
        lines.append("  planned but missing: %s" % ", ".join(missing))
    if extra:
        lines.append("  present but not planned: %s" % ", ".join(extra))
    folded = {s.casefold() for s in missing} & {s.casefold() for s in extra}
    if folded:
        lines.append("  (symbols are compared exactly, including letter case)")
    lines.append("  A different sample is a different experiment: nothing was dropped or added to make it fit.")
    return lines


def load_for_prepare(plan_path: str, plan_digest: Optional[str] = None) -> dict:
    """Read a plan for paperarena prepare --plan. The plan file is only read."""
    data, doc = read_plan(plan_path)
    digest = _sha(data)
    if plan_digest is not None and clean_digest(plan_digest) != digest:
        raise PlanProblem(["plan %s is not the one the digest you gave was taken from; nothing was prepared"
                           % os.path.basename(plan_path),
                           "  digest given    %s" % clean_digest(plan_digest),
                           "  this plan file  %s" % digest])
    return {"doc": doc, "sample_problems": sample_problems, "path": os.path.abspath(plan_path),
            "name": os.path.basename(plan_path), "sha256": digest, "bytes": len(data),
            "digest_given": plan_digest is not None}


def prepare_main(argv=None) -> int:
    """paperarena prepare: the ordinary preparation command, able to take --plan."""
    from . import prepare
    return prepare.main(argv, plan_loader=load_for_prepare)

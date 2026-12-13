"""Detailed overview page for a saved panel folder that has no run receipt.

After installation:

    python -m paperarena.panel_detail my-run --out my-run\\overview.html

PANEL_FOLDER must hold attribution.json, inputs.json and results/<id>.json.
Those are read and nothing else. Only FILE is written.

The page is the runner's overview (paperarena/panel.py, which this module
does not change, so every page the runner writes stays byte for byte what it
was) with two tables added or widened:

  * every entrant's gross profit or loss, fees and net profit or loss as sums
    across the separate matches, with each candidate's net gap against the
    benchmark;
  * every match in full: gross, fees and net for each entrant, and each
    candidate's net minus the same match's benchmark net.

Two things on this page only are also adjusted for small screens and keyboard
use: the assumptions grid never asks for more width than the screen has, and
each sideways-scrolling table region can be focused and scrolled with the
keyboard, has a name for screen readers and shows a focus outline.

No figure is computed from prices here. Every number is copied from
attribution.json or is a sum of numbers copied from it, and before the page
is written each one is reconciled: gross minus fees equals net, candidate net
minus benchmark net equals the recorded difference, the sums equal the
panel's recorded sums, and every results file has the digest attribution.json
records for it. A folder that fails any of these gets no page.

A folder with run.json is refused: there the receipt pins the overview that
the runner wrote, and python -m paperarena.verify checks it.

Exit status: 0 written, 1 refused (nothing written), 2 bad usage. Offline.
Simulated results on the saved tapes; no claim about the future.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from decimal import Decimal
from typing import List

from . import attribution, panel
from .panel import _cls, _e, _money

_EXTRA_CSS = """tbody th{text-align:left;font-weight:600;vertical-align:top;border-bottom:1px solid var(--line);border-right:1px solid var(--line);padding:7px 10px;white-space:nowrap}
tbody tr.first td,tbody tr.first th{border-top:2px solid var(--line)}
td.na{color:var(--muted)}
.facts{grid-template-columns:repeat(auto-fit,minmax(min(300px,100%),1fr))}
.scroll:focus-visible{outline:3px solid var(--tag);outline-offset:2px}
"""
_SCROLL = '<div class="scroll">'

_OLD_TOTALS = "<h2>Profit or loss of every entrant</h2>"
_EVERY = "<h2>Every match</h2>"
_CHECKED = "<h2>What was checked</h2>"
_RECEIPT_LINE = ("<li>The files beside this page are listed with their SHA-256 in <code>run.json</code>. The figures on "
                 "this page come from <code>attribution.json</code>; each match's decisions and fills are in "
                 "<code>results/</code>.</li>")


class OverviewProblem(Exception):
    """The page is refused. Nothing is written."""


def _d(text) -> Decimal:
    return Decimal(str(text))


def figures(doc: dict) -> dict:
    """Every number the two tables show, copied from the attribution result
    and reconciled. Raises OverviewProblem on the first figure that does not
    add up."""
    pnl, matches = doc["panel"], doc["matches"]
    bench = matches[0]["benchmark"]
    cands = [c for c in attribution.ENTRANT_ORDER if c in pnl["per_candidate"]]
    cands += [c for c in sorted(pnl["per_candidate"]) if c not in cands]
    entrants = [bench] + cands
    rows = []
    for m in matches:
        if m["benchmark"] != bench:
            raise OverviewProblem("match %s names a different benchmark" % m["id"])
        b_net = _d(m["entrants"][bench]["net_pnl"])
        for e in entrants:
            a = m["entrants"][e]
            gross, fees, net = _d(a["gross_pnl"]), _d(a["fees"]), _d(a["net_pnl"])
            if gross - fees != net:
                raise OverviewProblem("%s %s: gross %s minus fees %s is not net %s" % (m["id"], e, gross, fees, net))
            if fees != _d(m["parameters"]["fee_per_filled_order"]) * a["orders"]:
                raise OverviewProblem("%s %s: fees are not the fee per filled order times the filled orders" % (m["id"], e))
            gap = None
            if e != bench:
                gap = _d(m["paired"][e]["net_difference"])
                if net - b_net != gap:
                    raise OverviewProblem("%s %s: net %s minus %s net %s is not the recorded difference %s"
                                          % (m["id"], e, net, bench, b_net, gap))
            rows.append({"match": m["id"], "entrant": e, "gross": gross, "fees": fees, "net": net, "gap": gap,
                         "orders": a["orders"]})
    totals = {}
    for e in entrants:
        mine = [r for r in rows if r["entrant"] == e]
        t = {k: sum((r[k] for r in mine), Decimal(0)) for k in ("gross", "fees", "net")}
        t["orders"] = sum(r["orders"] for r in mine)
        t["gap"] = None
        if t["gross"] - t["fees"] != t["net"]:
            raise OverviewProblem("%s: the summed gross minus the summed fees is not the summed net" % e)
        totals[e] = t
    for c in cands:
        gap = _d(pnl["per_candidate"][c]["sum_net_difference"])
        if totals[c]["net"] - totals[bench]["net"] != gap or sum((r["gap"] for r in rows if r["entrant"] == c), Decimal(0)) != gap:
            raise OverviewProblem("%s: summed net minus %s summed net is not the panel's recorded sum %s" % (c, bench, gap))
        totals[c]["gap"] = gap
    return {"benchmark": bench, "candidates": cands, "entrants": entrants, "rows": rows, "totals": totals,
            "matches": pnl["matches"]}


def _swap(page: str, old: str, new: str) -> str:
    if page.count(old) != 1:
        raise OverviewProblem("the runner's overview no longer has the expected layout (%r)" % old[:40])
    return page.replace(old, new)


def _name_scroll_regions(page: str) -> str:
    """Make every sideways-scrolling table region reachable and scrollable from the keyboard, named after the
    heading it sits under. Touch and mouse scrolling are as before (the region keeps overflow-x:auto)."""
    parts = page.split(_SCROLL)
    out, seen = [parts[0]], set()
    for before, part in zip(parts, parts[1:]):
        so_far = "".join(out)
        a = so_far.rfind("<h2>")
        b = so_far.find("</h2>", a)
        if a < 0 or b < 0 or "<" in so_far[a + 4:b]:
            raise OverviewProblem("the runner's overview no longer has the expected layout (table heading)")
        label = "%s: table, scrolls sideways" % so_far[a + 4:b]          # the heading text is already escaped
        if label in seen:
            raise OverviewProblem("two tables share the heading %r" % so_far[a + 4:b])
        seen.add(label)
        out.append('<div class="scroll" role="region" tabindex="0" aria-label="%s">' % label)
        out.append(part)
    return "".join(out)


def render_detailed_overview(doc: dict, info: dict) -> str:
    """The runner's page with the gross, fees, net and gap tables. `info` is
    the runner's info plus "attribution_sha256"."""
    fig = figures(doc)
    n, bench, cands, entrants = fig["matches"], fig["benchmark"], fig["candidates"], fig["entrants"]
    scen = "1 archived scenario" if n == 1 else "%d separate archived scenarios" % n
    of_n = "" if n == 1 else ", sum of %d" % n
    cash = _money(doc["panel"]["parameters"]["initial_cash"])
    page = panel.render_overview(doc, info)
    page = _swap(page, "</style>", _EXTRA_CSS + "</style>")

    T: List[str] = ["<h2>Gross, fees and net of every entrant</h2>"]
    T.append('<div class="note"><p><b>%s, not a pooled portfolio.</b> Each row adds up %s. '
             "No single account ever held these positions together, so a row is not the result of "
             "one portfolio that could have been run.</p>"
             "<p>Gross P&amp;L is profit or loss before fees. Net P&amp;L = gross P&amp;L minus fees. Net gap is the "
             "candidate's net P&amp;L minus %s's net P&amp;L. A positive gap beside a negative net means the candidate "
             "lost less than %s. It does not mean the candidate made money.</p></div>"
             % ("One archived scenario" if n == 1 else "Sums across %s" % scen,
                "one %s paper account" % cash if n == 1 else "%d separate %s paper accounts, one per match" % (n, cash),
                _e(bench), _e(bench)))
    T.append('<div class="scroll"><table><thead><tr><th>Entrant</th><th>Gross P&amp;L%s</th><th>Fees%s</th>'
             "<th>Net P&amp;L%s</th><th>Net gap vs %s</th><th>Filled orders</th></tr></thead><tbody>"
             % (of_n, of_n, of_n, _e(bench)))
    for e in entrants:
        t = fig["totals"][e]
        gap = '<td class="na">benchmark</td>' if e == bench else '<td class="%s">%s</td>' % (_cls(t["gap"]), _money(t["gap"], True))
        T.append('<tr><td>%s%s</td><td class="%s">%s</td><td>%s</td><td class="%s">%s</td>%s<td>%d</td></tr>' % (
            _e(e), " (benchmark)" if e == bench else "", _cls(t["gross"]), _money(t["gross"], True), _money(t["fees"]),
            _cls(t["net"]), _money(t["net"], True), gap, t["orders"]))
    T.append("</tbody></table></div>")
    T.append('<p class="small">Each net gap equals that candidate\'s &ldquo;Sum after fees&rdquo; in the table above. '
             "These are %s; they do not show what one account trading all of them would have done.</p>"
             % ("one scenario's figures" if n == 1 else "sums across %s" % scen))
    start, end = page.index(_OLD_TOTALS), page.index(_EVERY)
    if not (page.count(_OLD_TOTALS) == page.count(_EVERY) == 1 and start < end):
        raise OverviewProblem("the runner's overview no longer has the expected layout (totals table)")
    page = page[:start] + "\n".join(T) + "\n" + page[end:]

    F: List[str] = ["<h2>Every match in full: gross, fees, net and gap</h2>"]
    F.append('<p class="small">One row per account. Net P&amp;L = gross P&amp;L minus fees. Net gap is the candidate\'s '
             "net P&amp;L minus %s's net P&amp;L <b>in the same match</b>: above zero is a win, zero a tie, below zero a "
             "loss. The net and gap figures are the same ones as in the table above.</p>" % _e(bench))
    F.append('<div class="scroll"><table><thead><tr><th>Match</th><th class="l">Entrant</th><th>Gross P&amp;L</th>'
             "<th>Fees</th><th>Net P&amp;L</th><th>Net gap vs same-match %s</th></tr></thead><tbody>" % _e(bench))
    for r in fig["rows"]:
        first = r["entrant"] == bench
        head = '<th scope="row" rowspan="%d">%s</th>' % (len(entrants), _e(r["match"])) if first else ""
        gap = '<td class="na">benchmark</td>' if first else '<td class="%s">%s</td>' % (_cls(r["gap"]), _money(r["gap"], True))
        F.append('<tr%s>%s<td class="l">%s</td><td class="%s">%s</td><td>%s</td><td class="%s">%s</td>%s</tr>' % (
            ' class="first"' if first else "", head, _e(r["entrant"]), _cls(r["gross"]), _money(r["gross"], True),
            _money(r["fees"]), _cls(r["net"]), _money(r["net"], True), gap))
    F.append("</tbody></table></div>")
    page = _swap(page, _CHECKED, "\n".join(F) + "\n" + _CHECKED)
    page = _swap(page, _RECEIPT_LINE,
                 "<li>This page was rendered from <code>attribution.json</code> (SHA-256 <code>%s</code>) in this folder, "
                 "and every figure on it was copied from that file or is a sum of figures copied from it. Before the page "
                 "was written, gross minus fees was checked against net for every account, and candidate net minus "
                 "benchmark net against the recorded gap for every match and for the sums. Each match's decisions and "
                 "fills are in <code>results/</code>.</li>" % _e(info["attribution_sha256"]))
    return _name_scroll_regions(page)


def _read(path: str, what: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        raise OverviewProblem("%s is missing or unreadable: %s" % (what, path))


def build_page(folder: str, name: str = None) -> bytes:
    """Read a saved panel folder and return the page's bytes. Reads only."""
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        raise OverviewProblem("not a folder: %s" % folder)
    if os.path.exists(os.path.join(folder, "run.json")):
        raise OverviewProblem("this folder has run.json: its overview is the one the receipt records. "
                              "Check it with python -m paperarena.verify; it is not replaced here.")
    raw = _read(os.path.join(folder, "attribution.json"), "attribution.json")
    listing = _read(os.path.join(folder, "inputs.json"), "the panel list inputs.json")
    try:
        doc = json.loads(raw.decode("utf-8"))
        spec = json.loads(listing.decode("utf-8"))
        ok = (doc["complete"] is True and not doc["problems"] and doc["replayed_from_tapes"] is True
              and doc["checked_against_panel_list"] == "inputs.json"
              and doc["panel"]["matches"] == len(doc["matches"]) == len(spec["matches"])
              and [m["id"] for m in doc["matches"]] == sorted(m["id"] for m in spec["matches"]))
    except (ValueError, KeyError, TypeError):
        raise OverviewProblem("attribution.json or inputs.json is not the expected JSON")
    if not ok:
        raise OverviewProblem("attribution.json is not a complete, replayed attribution of the matches in inputs.json")
    for m in doc["matches"]:
        report = _read(os.path.join(folder, "results", m["report_file"]), "the report of %s" % m["id"])
        if hashlib.sha256(report).hexdigest() != m["report_sha256"]:
            raise OverviewProblem("results/%s is not the report attribution.json records" % m["report_file"])
    info = {"name": name or os.path.basename(folder) or "panel", "list_file": "inputs.json",
            "list_sha256": hashlib.sha256(listing).hexdigest(), "synthetic": spec.get("synthetic") is True,
            "description": spec.get("description") or "", "attribution_sha256": hashlib.sha256(raw).hexdigest()}
    try:
        return render_detailed_overview(doc, info).encode("utf-8")
    except (KeyError, TypeError, ArithmeticError):
        raise OverviewProblem("attribution.json does not hold the figures this page needs")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m paperarena.panel_detail",
        description="Write the detailed overview page of a saved panel folder from its attribution.json. "
                    "Reads the folder, writes only --out. Offline.")
    ap.add_argument("panel_folder", help="folder with attribution.json, inputs.json and results/ (and no run.json)")
    ap.add_argument("--out", required=True, metavar="FILE", help="the page to write (an existing file is replaced)")
    ap.add_argument("--name", help="panel name shown on the page (default: the folder's name)")
    args = ap.parse_args(argv)
    try:
        data = build_page(args.panel_folder, args.name)
        out = os.path.abspath(args.out)
        if os.path.isdir(out) or os.path.basename(out) in ("attribution.json", "inputs.json", "run.json"):
            raise OverviewProblem("--out must be the page file, not %s" % out)
        fd, tmp = tempfile.mkstemp(prefix=".overview-", suffix=".tmp", dir=os.path.dirname(out))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, out)
        except OSError:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
    except OverviewProblem as exc:
        print("error: %s" % exc, file=sys.stderr)
        print("No page was written. Exit status 1.", file=sys.stderr)
        return 1
    except OSError as exc:
        print("error: could not write the page: %s" % exc, file=sys.stderr)
        print("No page was written. Exit status 1.", file=sys.stderr)
        return 1
    print("wrote %s (%d bytes, SHA-256 %s)" % (out, len(data), hashlib.sha256(data).hexdigest()))
    print("every figure was copied from attribution.json and reconciled (gross - fees = net; candidate net - benchmark net = gap)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Command line for PaperArena. Offline, paper money only.

    python -m paperarena walkthrough two-asset
    python -m paperarena demo --open
    python -m paperarena verify paperarena-demo
    python -m paperarena walkthrough shared-cash
    python -m paperarena walkthrough depth
    python -m paperarena walkthrough recovery
    python -m paperarena backtest --csv FILE --qty 4 --fee 0.10 --cash 1000 [--liquidate]
    python -m paperarena drawdown 500 530 506 522 503 531
    python -m paperarena size --cash 5000 --budget 48 --entry 40.00 --stop 39.20 --fee 1
    python -m paperarena arena --csv FILE --holdout-start YYYY-MM-DD [--json report.json]
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile

from . import Account, EngineError, FeePolicy, __version__
from .backtest import (DataError, load_open_close_csv, load_quote_tape_csv, run_buy_and_hold,
                       run_close_momentum)
from . import arena as arena_mod
from .metrics import max_drawdown, max_shares_for_risk
from .persist import CheckpointStore
from .stream import SequencedProcessor

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
NOTE = "Paper simulation of a fixed rule on a small sample. It is not evidence of future returns."


def _money(x) -> str:
    return "%.2f" % x


def _print_replay(r, symbols) -> None:
    print("%-11s %-34s %10s %-10s %10s" % ("day", "fills", "cash", "held", "equity"))
    for row in r.rows:
        fills = ", ".join("%s %d %s @ %s%s" % (f.side, f.qty, f.symbol, f.price, " (close)" if f.when == "close" else "")
                          for f in row["fills"]) or "-"
        held = "/".join(str(row["held"][s]) for s in symbols)
        print("%-11s %-34s %10s %-10s %10s" % (row["day"], fills, _money(row["cash"]), held, _money(row["equity"])))
    dd = r.drawdown()
    print("final equity %s | P&L vs cash %s (%s%%) | fees %s | max drawdown %s (%s%% of %s)" % (
        _money(r.final_equity), _money(r.pnl), r.return_pct.quantize(r.return_pct.__class__("0.001")),
        _money(r.fees), _money(dd["dollars"]), dd["pct"].quantize(dd["pct"].__class__("0.01")), _money(dd["peak"])))
    for s in r.signals:
        if not s["outcome"].startswith("fills"):
            print("signal %s %s %s: %s" % (s["day"], s["symbol"], s["signal"], s["outcome"]))


def wt_two_asset() -> None:
    days = load_quote_tape_csv(os.path.join(FIXTURES, "two-asset-tape.csv"))
    r = run_close_momentum(days, ["A", "B"], "1000", 8, FeePolicy("per_order", "0.60"))
    print("Two-asset seven-day replay (start $1,000, up to 8 shares, $0.60 per filled order)")
    _print_replay(r, ["A", "B"])
    print("half-spread paid vs open midpoints: %s" % _money(r.half_spread_cost))


def wt_shared_cash() -> None:
    a = Account("1000", fee=FeePolicy("per_order", "1"))

    def show(label):
        print("%-28s A %2d  B %2d  cash %8s  reserved %8s  available %8s" % (
            label, a.held("A"), a.held("B"), _money(a.cash), _money(a.reserved), _money(a.available)))

    print("Two buy orders sharing $1,000 (reserve limit x qty + $1 until first fill; clip once on arrival)")
    oa = a.submit_limit_buy("A", 14, "40", order_id="A1"); show("admit %d A @ 40" % oa.admitted)
    ob = a.submit_limit_buy("B", 20, "30", order_id="B1"); show("admit %d B @ 30 (asked 20)" % ob.admitted)
    a.fill("A1", 6, "39.50"); show("fill 6 A @ 39.50")
    a.fill("B1", 14, "29.80"); show("fill 14 B @ 29.80")
    a.ack_cancel("A1"); show("cancel rest of A")
    v = a.valuation({"A": "38.90", "B": "30.10"})
    print("marked at 38.90 / 30.10: equity %s, P&L %s (reserved cash is inside cash, never added)" % (
        _money(v["equity"]), _money(v["equity"] - 1000)))


def wt_depth() -> None:
    a = Account("50", fee=FeePolicy("per_order", "1"), positions={"Z": 7})
    print("Depth-limited sell: $50 cash, 7 Z, bids 2 @ 10.00 and 3 @ 9.80, $1 per order")
    print("top-of-book reporting mark: %s (a mark, not cash)" % _money(a.equity({"Z": "10.00"})))
    o = a.submit_sell("Z", 7)
    for e in a.match(o.id, [("10.00", 2), ("9.80", 3)]):
        print("  sold %d @ %s (fee %s)" % (e.qty, e.price, e.fee))
    v = a.valuation({})
    print("cash %s | owned %d | pending %d | equity: %s (known minimum %s; nothing imputed)" % (
        _money(a.cash), a.held("Z"), o.remaining, v["status"], _money(v["known_minimum"])))


def wt_recovery() -> None:
    stream = [
        {"seq": 211, "type": "ORDER_ACCEPTED", "order_id": "M1", "symbol": "M", "side": "sell", "qty": 4},
        {"seq": 212, "type": "FILL", "order_id": "M1", "exec_id": "m-212", "qty": 2, "price": "30"},
        {"seq": 212, "type": "FILL", "order_id": "M1", "exec_id": "m-212", "qty": 2, "price": "30"},
        {"seq": 213, "type": "HALT", "symbol": "M"},
        {"seq": 214, "type": "CANCEL_ACK", "order_id": "M1"},
        {"seq": 215, "type": "RESUME", "symbol": "M"},
    ]
    with tempfile.TemporaryDirectory() as d:
        store = CheckpointStore(os.path.join(d, "checkpoint.json"))
        base = SequencedProcessor(Account("500", fee=FeePolicy("per_order", "1"), positions={"M": 4}), 210)
        store.save(base.checkpoint())
        print("Durable checkpoint after seq 210: cash 500.00, 4 M. Crash loses in-memory seq 211-212.")
        p = SequencedProcessor.restart(store)
        for e in stream:
            status = p.receive(e)
            a = p.account
            print("  seq %d %-14s %-9s cash %s  owned %d  open %d  fees %s  halted %s" % (
                e["seq"], e["type"], status, _money(a.cash), a.held("M"), a.open_quantity("M"),
                _money(a.fees_total), "yes" if "M" in a.halted else "no"))
        again = SequencedProcessor.restart(store)
        print("restart from disk again: seq %d, cash %s, owned %d" % (
            again.last_seq, _money(again.account.cash), again.account.held("M")))


WALKTHROUGHS = {"two-asset": wt_two_asset,
                "shared-cash": wt_shared_cash, "depth": wt_depth, "recovery": wt_recovery}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="paperarena", description="Offline long-only paper-trading simulator.")
    ap.add_argument("--version", action="version", version="paperarena " + __version__)
    sub = ap.add_subparsers(dest="cmd")

    argv = list(sys.argv[1:] if argv is None else argv)
    sub.add_parser("prepare", help="bundle CSV prices using dates or a saved plan")
    if argv and argv[0] == "prepare":
        from .planfile import prepare_main
        return prepare_main(argv[1:])
    sub.add_parser("portfolio", help="run four strategies on your own CSV files or list saved runs")
    if argv and argv[0] == "portfolio":
        from . import portfolio_run
        return portfolio_run.main(argv[1:])
    demo = sub.add_parser("demo", help="build an offline dashboard with synthetic or historical prices")
    demo.add_argument("--out", default="paperarena-demo", metavar="NEW_DIR",
                      help="new output folder (default: paperarena-demo)")
    demo.add_argument("--historical", action="store_true", help="replay the bundled Q1 2017 US stock prices")
    demo.add_argument("--open", action="store_true", help="open the dashboard in your browser")
    verify = sub.add_parser("verify", help="replay a saved portfolio and compare its files and dashboard")
    verify.add_argument("directory", metavar="RUN_DIR")
    verify.add_argument("--panel", help="original inputs.json for a run created from a prepared panel")

    w = sub.add_parser("walkthrough", help="replay a verified exercise through the engine")
    w.add_argument("name", choices=sorted(WALKTHROUGHS) + ["all"])

    b = sub.add_parser("backtest", help="close-to-close rule on a Date,Open,Close CSV")
    b.add_argument("--csv", required=True)
    b.add_argument("--symbol", default="AAPL")
    b.add_argument("--qty", type=int, required=True, help="whole shares per entry")
    b.add_argument("--fee", default="0", help="fee per filled order, e.g. 0.10")
    b.add_argument("--cash", default="1000")
    b.add_argument("--liquidate", action="store_true", help="sell any holding at the final close")

    d = sub.add_parser("drawdown", help="max drawdown from the running high")
    d.add_argument("values", nargs="+")

    z = sub.add_parser("size", help="whole-share size from a loss budget and cash")
    for name in ("cash", "budget", "entry", "stop", "fee"):
        z.add_argument("--" + name, required=True)

    a = sub.add_parser("arena", help="buy-and-hold vs three long/flat rules on a Date,Open,Close CSV")
    a.add_argument("--csv", required=True, help="file with Date,Open,Close columns")
    a.add_argument("--holdout-start", required=True, metavar="YYYY-MM-DD",
                   help="first evaluation session; the 11 sessions before it are warm-up")
    a.add_argument("--json", metavar="FILE", help="also write the full report as JSON")
    a.add_argument("--cash", default=arena_mod.DEFAULT_CASH, help="initial cash per entrant (default 10000)")
    a.add_argument("--cap", type=int, default=arena_mod.DEFAULT_CAP, help="share cap per trade (default 10)")
    a.add_argument("--fee", default=arena_mod.DEFAULT_FEE, help="fee per filled order (default 1)")
    a.add_argument("--symbol", default="ASSET", help="label only")

    args = ap.parse_args(argv)
    try:
        return _run(ap, args)
    except (DataError, EngineError, OSError, ValueError, TypeError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        print("No result was produced.", file=sys.stderr)
        return 1


def _run(ap, args) -> int:
    if args.cmd == "demo":
        from .demo import create
        return create(args.out, args.open, historical=args.historical)
    if args.cmd == "verify":
        from . import portfolio_run
        verify_args = ["--verify", args.directory]
        if args.panel:
            verify_args.extend(["--panel", args.panel])
        return portfolio_run.main(verify_args)
    if args.cmd == "walkthrough":
        names = sorted(WALKTHROUGHS) if args.name == "all" else [args.name]
        for i, n in enumerate(names):
            if i:
                print()
            WALKTHROUGHS[n]()
        print("\n" + NOTE)
    elif args.cmd == "backtest":
        days = load_open_close_csv(args.csv, args.symbol)
        if args.qty < 1:
            raise ValueError("--qty must be at least 1")
        fee = FeePolicy("per_order", args.fee)
        r = run_close_momentum(days, [args.symbol], args.cash, args.qty, fee, liquidate_at_final_close=args.liquidate)
        _print_replay(r, [args.symbol])
        bh = run_buy_and_hold(days, args.symbol, args.qty, args.cash, fee)
        print("matched buy and hold (%d shares): final %s" % (args.qty, _money(bh.final_equity)))
        print("\n" + NOTE)
    elif args.cmd == "drawdown":
        dd = max_drawdown(args.values)
        rec = "none" if dd["recovery_index"] is None else "observation %d" % (dd["recovery_index"] + 1)
        print("peak %s (observation %d) | trough %s (observation %d) | drawdown %s = %.2f%% | first recovery: %s" % (
            dd["peak"], dd["peak_index"] + 1, dd["trough"], dd["trough_index"] + 1, dd["dollars"], dd["pct"], rec))
    elif args.cmd == "size":
        r = max_shares_for_risk(args.cash, args.budget, args.entry, args.stop, args.fee)
        print("shares %d (risk allows %d, cash allows %d; %s binds) | planned loss %s | cash after entry %s" % (
            r["shares"], r["by_risk"], r["by_cash"], r["binding"], _money(r["planned_loss"]), _money(r["cash_after_entry"])))
    elif args.cmd == "arena":
        if args.json and arena_mod.same_file(args.json, args.csv):
            raise ValueError("--json %s names the input file %s (same path, a link to it, or a name that "
                             "differs only in letter case); choose another output file" % (args.json, args.csv))
        if args.json and os.path.isdir(args.json):
            raise ValueError("--json %s is a folder" % args.json)
        report = arena_mod.run_file(args.csv, args.holdout_start, args.cash, args.cap, args.fee, args.symbol,
                                    engine_version=__version__)
        text = arena_mod.report_json(report)
        if args.json:
            if arena_mod.same_file(args.json, args.csv):      # checked again right before writing
                raise ValueError("--json names the input file; nothing was written")
            with open(args.json, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        sys.stdout.write(arena_mod.render_text(report))
        if args.json:
            print("JSON report written to %s (sha256 %s)" % (
                args.json, __import__("hashlib").sha256(text.encode("utf-8")).hexdigest()))
    else:
        ap.print_help()
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

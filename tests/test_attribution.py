"""Fee attribution on hand-built ledgers and reports from synthetic tapes."""
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal

import paperarena
from paperarena.arena import build_report, report_json, run_match
from paperarena.attribution import (InputProblem, SCHEMA, analyse_report, break_even, main, pool, run, to_json)

PACKAGE_DIR = os.path.dirname(paperarena.__file__)
CANDS = ["momentum1", "sma5", "breakout10"]


def D(x):
    return Decimal(str(x))


# ------------------------------------------------------------ hand-built reports
def hand_report(ledgers, fee="1", cash="10000", cap=10, tape_sha="a" * 64, start="2031-01-14", symbol="HAND"):
    """A minimal, internally consistent arena report from fill lists.
    ledgers: {entrant: [(date, side, qty, price), ...]}. The first entrant is
    the benchmark. cash_after / held_after are filled in by plain ledger
    arithmetic so the tests can then break them on purpose."""
    fee_d, entrants, rows = D(fee), {}, []
    for i, (eid, trades) in enumerate(ledgers.items()):
        c, h, fills = D(cash), 0, []
        for date, side, qty, price in trades:
            c += (qty * D(price) - fee_d) if side == "sell" else -(qty * D(price) + fee_d)
            h += -qty if side == "sell" else qty
            fills.append({"entrant": eid, "date": date, "session": "open", "side": side, "qty": qty,
                          "price": str(price), "fee": fee, "cash_after": format(c, "f"), "held_after": h,
                          "reason": "hand"})
        entrants[eid] = {"fills": fills, "decisions": [], "unfilled_entries": [],
                         "equity_at_closes": [{"date": "2031-01-20", "equity": format(c, "f"), "held": h}]}
        rows.append({"id": eid, "role": "benchmark" if i == 0 else "candidate", "ending_equity": format(c, "f"),
                     "net_profit": format(c - D(cash), "f"), "fills": len(fills),
                     "fees_paid": format(fee_d * len(fills), "f")})
    bench = D(rows[0]["ending_equity"])
    for r in rows:
        d = D(r["ending_equity"]) - bench
        r["vs_benchmark_dollars"] = format(d, "f")
        r["vs_benchmark"] = "benchmark" if r is rows[0] else "above" if d > 0 else "below" if d < 0 else "tie"
    order = list(ledgers)
    rows.sort(key=lambda r: (-D(r["ending_equity"]), order.index(r["id"])))
    for k, r in enumerate(rows):
        r["rank"] = rows[k - 1]["rank"] if k and rows[k - 1]["ending_equity"] == r["ending_equity"] else k + 1
    return {"schema": "paperarena.arena.report/2",
            "manifest": {"engine_version": "hand", "rules_version": "arena-1",
                         "parameters": {"initial_cash": cash, "fee_per_filled_order": fee, "share_cap_per_trade": cap,
                                        "holdout_start": start, "symbol_label": symbol, "warmup_sessions": 11},
                         "input": {"file_name": "hand.csv", "file_sha256": tape_sha},
                         "date_bounds": {"evaluation_first_session": start, "evaluation_last_session": "2031-01-20",
                                         "evaluation_sessions": 5, "warmup_sessions": 11}},
            "leaderboard": rows, "entrants": entrants,
            "fill_audit": [f for e in order for f in entrants[e]["fills"]]}


def trip(day, buy, sell, qty=10):
    return [("2031-01-%02d" % day, "buy", qty, buy), ("2031-01-%02d" % (day + 1), "sell", qty, sell)]


# Benchmark: one round trip 10 @ 50.00 -> 10 @ 50.00. Gross 0, 2 orders, fees 2, net -2.
BENCH = trip(14, "50.00", "50.00")


class HandLedger(unittest.TestCase):
    def test_gross_fees_net_and_paired_differences(self):
        # busy:  10 @ 50.00 -> 50.70 (+7.00), 10 @ 51.00 -> 50.80 (-2.00), 10 @ 50.00 -> 50.10 (+1.00)
        #        gross +6.00, 6 orders, fees 6, net 0.00
        # quiet: 10 @ 50.00 -> 49.90: gross -1.00, 2 orders, fees 2, net -3.00
        rep = hand_report({"buy_and_hold": BENCH,
                           "busy": trip(14, "50.00", "50.70") + trip(16, "51.00", "50.80") + trip(18, "50.00", "50.10"),
                           "quiet": trip(14, "50.00", "49.90")})
        a = analyse_report(rep)
        e = a["entrants"]
        self.assertEqual((e["buy_and_hold"]["gross_pnl"], e["buy_and_hold"]["fees"], e["buy_and_hold"]["net_pnl"]),
                         (D(0), D(2), D(-2)))
        self.assertEqual((e["busy"]["orders"], e["busy"]["buy_orders"], e["busy"]["sell_orders"]), (6, 3, 3))
        self.assertEqual((e["busy"]["purchase_cost"], e["busy"]["sale_proceeds"]), (D(1510), D(1516)))
        self.assertEqual((e["busy"]["gross_pnl"], e["busy"]["fees"], e["busy"]["net_pnl"]), (D(6), D(6), D(0)))
        self.assertEqual(e["busy"]["ending_equity"], D(10000))
        self.assertEqual((e["busy"]["shares_bought"], e["busy"]["shares_sold"], e["busy"]["terminal_holding"]), (30, 30, 0))
        p = a["paired"]["busy"]
        # vs benchmark: gross +6.00 - 0 = +6.00 ; 6 - 2 = 4 extra orders ; fees 6 - 2 = +4 ; net +6 - 4 = +2.00
        self.assertEqual((p["gross_difference"], p["extra_orders"], p["incremental_fees"], p["net_difference"]),
                         (D(6), 4, D(4), D(2)))
        self.assertEqual((p["outcome"], p["before_fees"], p["fees_changed_the_outcome"]), ("above", "above", False))
        # break-even: 6.00 / 4 = 1.50 per filled order
        self.assertEqual((p["break_even"]["kind"], p["break_even"]["fee"], p["break_even"]["fee_exact"]),
                         ("ahead_below_fee", "1.500000", "3/2"))
        q = a["paired"]["quiet"]
        # quiet: gross -1.00, same 2 orders: fee cancels, behind by 1.00 at any fee
        self.assertEqual((q["gross_difference"], q["extra_orders"], q["incremental_fees"], q["net_difference"]),
                         (D(-1), 0, D(0), D(-1)))
        self.assertEqual((q["break_even"]["kind"], q["break_even"]["defined"], q["break_even"]["fee"]),
                         ("fee_neutral", False, None))
        self.assertIn("behind by 1.00 at any fee", q["break_even"]["explanation"])

    def test_fees_flip_the_outcome(self):
        # busy: gross +3.00 on 6 orders (4 extra). Net vs benchmark = 3 - 4 = -1.00. Break-even 3/4 = 0.75.
        rep = hand_report({"buy_and_hold": BENCH,
                           "busy": trip(14, "50.00", "50.30") + trip(16, "50.00", "50.00") + trip(18, "50.00", "50.00")})
        p = analyse_report(rep)["paired"]["busy"]
        self.assertEqual((p["gross_difference"], p["net_difference"]), (D(3), D(-1)))
        self.assertEqual((p["before_fees"], p["outcome"], p["fees_changed_the_outcome"]), ("above", "below", True))
        self.assertEqual((p["break_even"]["fee"], p["break_even"]["fee_exact"]), ("0.750000", "3/4"))
        self.assertEqual(p["break_even"]["at_actual_fee"], "below")

    def test_break_even_that_does_not_end_in_cents(self):
        # busy: gross +1.00 on 8 orders (6 extra): break-even 1/6 = 0.1666..., shown as 0.166667, kept exactly as 1/6
        rep = hand_report({"buy_and_hold": BENCH,
                           "busy": trip(14, "50.00", "50.10") + trip(16, "50.00", "50.00") + trip(18, "50.00", "50.00")
                           + trip(20, "50.00", "50.00")})
        be = analyse_report(rep)["paired"]["busy"]["break_even"]
        self.assertEqual((be["fee"], be["fee_exact"], be["kind"]), ("0.166667", "1/6", "ahead_below_fee"))

    def test_exact_tie_at_the_actual_fee(self):
        # busy: gross +4.00 on 6 orders (4 extra) at fee 1: net difference exactly 0. Break-even 1.00 = the fee.
        rep = hand_report({"buy_and_hold": BENCH,
                           "busy": trip(14, "50.00", "50.40") + trip(16, "50.00", "50.00") + trip(18, "50.00", "50.00")})
        p = analyse_report(rep)["paired"]["busy"]
        self.assertEqual((p["net_difference"], p["outcome"], p["before_fees"]), (D(0), "tie", "above"))
        self.assertEqual((p["break_even"]["fee"], p["break_even"]["at_actual_fee"]), ("1.000000", "tie"))
        self.assertTrue(p["fees_changed_the_outcome"])

    def test_no_fills_at_all(self):
        # idle: no orders. Gross 0, fees 0, net 0. vs benchmark (gross 0, fees 2): gross diff 0, -2 extra orders,
        # incremental fees -2, net +2.00. Level before fees, ahead at any fee above zero.
        rep = hand_report({"buy_and_hold": BENCH, "idle": []})
        a = analyse_report(rep)
        self.assertEqual((a["entrants"]["idle"]["orders"], a["entrants"]["idle"]["gross_pnl"],
                          a["entrants"]["idle"]["fees"], a["entrants"]["idle"]["net_pnl"]), (0, D(0), D(0), D(0)))
        p = a["paired"]["idle"]
        self.assertEqual((p["gross_difference"], p["extra_orders"], p["incremental_fees"], p["net_difference"]),
                         (D(0), -2, D(-2), D(2)))
        self.assertEqual((p["before_fees"], p["outcome"]), ("tie", "above"))
        self.assertEqual((p["break_even"]["kind"], p["break_even"]["tie_at_fee"]), ("always_ahead", "0.000000"))
        self.assertIn("2 fewer filled orders", p["break_even"]["explanation"])

    def test_nobody_trades(self):
        a = analyse_report(hand_report({"buy_and_hold": [], "idle": []}))
        p = a["paired"]["idle"]
        self.assertEqual((p["gross_difference"], p["extra_orders"], p["net_difference"], p["outcome"]), (D(0), 0, D(0), "tie"))
        self.assertEqual(p["break_even"]["kind"], "fee_neutral")
        self.assertIn("an exact tie at any fee", p["break_even"]["explanation"])

    def test_fewer_orders_and_behind_before_fees(self):
        # benchmark: two round trips, +5.00 and +1.00: gross +6.00, 4 orders, fees 4, net +2.00
        # lazy: one round trip +1.00: gross +1.00, 2 orders, fees 2, net -1.00
        # vs benchmark: gross -5.00, -2 extra orders, incremental fees -2, net -3.00.
        # Same fills at fee F: -5 + 2F. Ties at F = 2.50, ahead only ABOVE 2.50.
        rep = hand_report({"buy_and_hold": trip(14, "50.00", "50.50") + trip(16, "50.00", "50.10"),
                           "lazy": trip(14, "50.00", "50.10")})
        p = analyse_report(rep)["paired"]["lazy"]
        self.assertEqual((p["gross_difference"], p["extra_orders"], p["incremental_fees"], p["net_difference"]),
                         (D(-5), -2, D(-2), D(-3)))
        be = p["break_even"]
        self.assertEqual((be["kind"], be["fee"], be["fee_exact"], be["at_actual_fee"]),
                         ("ahead_above_fee", "2.500000", "5/2", "below"))
        self.assertIn("must EXCEED", be["explanation"])
        self.assertIn("2 fewer filled orders", be["explanation"])

    def test_fewer_orders_and_ahead_before_fees(self):
        rep = hand_report({"buy_and_hold": trip(14, "50.00", "50.10") + trip(16, "50.00", "50.00"),
                           "lazy": trip(14, "50.00", "50.30")})          # gross +3 vs +1, 2 fewer orders
        be = analyse_report(rep)["paired"]["lazy"]["break_even"]
        self.assertEqual((be["kind"], be["defined"], be["fee"]), ("always_ahead", False, None))

    def test_more_orders_and_not_ahead_before_fees(self):
        rep = hand_report({"buy_and_hold": BENCH,
                           "busy": trip(14, "50.00", "49.80") + trip(16, "50.00", "50.00")})   # gross -2, 2 extra
        p = analyse_report(rep)["paired"]["busy"]
        self.assertEqual((p["gross_difference"], p["net_difference"]), (D(-2), D(-4)))
        self.assertEqual((p["break_even"]["kind"], p["break_even"]["defined"], p["break_even"]["fee"]),
                         ("never_ahead", False, None))
        level = hand_report({"buy_and_hold": BENCH, "busy": trip(14, "50.00", "50.00") + trip(16, "50.00", "50.00")})
        be = analyse_report(level)["paired"]["busy"]["break_even"]
        self.assertEqual((be["kind"], be["tie_at_fee"]), ("never_ahead", "0.000000"))
        self.assertIn("a zero fee would be a tie", be["explanation"])


class BreakEvenFunction(unittest.TestCase):
    def test_every_region(self):
        # (gross difference, extra orders) -> kind, fee
        for g, n, kind, fee in (("3", 4, "ahead_below_fee", "0.750000"), ("0", 4, "never_ahead", None),
                                ("-3", 4, "never_ahead", None), ("3", 0, "fee_neutral", None),
                                ("0", 0, "fee_neutral", None), ("-3", 0, "fee_neutral", None),
                                ("3", -4, "always_ahead", None), ("0", -4, "always_ahead", "0.000000"),
                                ("-3", -4, "ahead_above_fee", "0.750000")):
            be = break_even(D(g), n)
            self.assertEqual((be["kind"], be["fee"]), (kind, fee), (g, n))
            self.assertTrue(be["explanation"])

    def test_outcome_at_fees_around_the_break_even(self):
        # +3 gross, 4 extra orders: 3 - 4F. F 0.74 -> +0.04 above; 0.75 -> tie; 0.76 -> -0.04 below
        self.assertEqual([break_even(D(3), 4, D(f))["at_actual_fee"] for f in ("0.74", "0.75", "0.76")],
                         ["above", "tie", "below"])
        # -3 gross, 4 fewer orders: -3 + 4F. The direction reverses.
        self.assertEqual([break_even(D(-3), -4, D(f))["at_actual_fee"] for f in ("0.74", "0.75", "0.76")],
                         ["below", "tie", "above"])


class PooledNotAveraged(unittest.TestCase):
    def two(self):
        # match X: busy +6.00 gross on 4 orders (2 extra): break-even 3.00
        # match Y: busy +2.00 gross on 8 orders (6 extra): break-even 0.3333
        x = analyse_report(hand_report({"buy_and_hold": BENCH, "busy": trip(14, "50.00", "50.60") + trip(16, "50.00", "50.00")},
                                       tape_sha="1" * 64))
        y = analyse_report(hand_report({"buy_and_hold": BENCH,
                                        "busy": trip(14, "50.00", "50.20") + trip(16, "50.00", "50.00")
                                        + trip(18, "50.00", "50.00") + trip(20, "50.00", "50.00")}, tape_sha="2" * 64))
        return x, y

    def test_pooled_break_even_divides_sums(self):
        x, y = self.two()
        self.assertEqual([m["paired"]["busy"]["break_even"]["fee"] for m in (x, y)], ["3.000000", "0.333333"])
        r = pool([x, y])["per_candidate"]["busy"]
        # sums: gross 6 + 2 = 8.00 ; extra orders 2 + 6 = 8 ; pooled break-even 8/8 = 1.00
        # (the average of the two ratios would be 1.6667, which is NOT used)
        self.assertEqual((r["sum_gross_difference"], r["sum_extra_orders"], r["sum_incremental_fees"]), (D(8), 8, D(8)))
        self.assertEqual((r["pooled_break_even"]["fee"], r["pooled_break_even"]["fee_exact"]), ("1.000000", "1/1"))
        # nets: X 6 - 2 = +4 ; Y 2 - 6 = -4 ; sum 0 ; mean 0 ; median 0 ; one win, one loss
        self.assertEqual((r["sum_net_difference"], r["mean_net_difference"], r["median_net_difference"]),
                         (D(0), "0.000000", D(0)))
        self.assertEqual((r["wins"], r["ties"], r["losses"]), (1, 0, 1))
        self.assertEqual((r["wins_before_fees"], r["ties_before_fees"], r["losses_before_fees"]), (2, 0, 0))
        self.assertEqual(r["pooled_break_even"]["at_actual_fee"], "tie")

    def test_no_pooled_break_even_when_fees_differ_between_matches(self):
        x, _ = self.two()
        z = analyse_report(hand_report({"buy_and_hold": BENCH, "busy": trip(14, "50.00", "50.60") + trip(16, "50.00", "50.00")},
                                       fee="2", tape_sha="3" * 64))
        p = pool([x, z])
        self.assertFalse(p["common_parameters"])
        be = p["per_candidate"]["busy"]["pooled_break_even"]
        self.assertEqual((be["kind"], be["defined"], be["fee"]), ("not_pooled", False, None))
        # dollars are still added: X net +4 ; Z gross +6, fees (4-2) x 2 = 4, net +2 ; sum +6
        self.assertEqual(p["per_candidate"]["busy"]["sum_net_difference"], D(6))

    def test_median_of_odd_and_even_counts(self):
        def m(gain, sha):
            return analyse_report(hand_report({"buy_and_hold": BENCH, "c": trip(14, "50.00", gain)}, tape_sha=sha * 64))
        ms = [m("50.10", "1"), m("50.50", "2"), m("49.00", "3")]      # nets +1, +5, -10
        r = pool(ms)["per_candidate"]["c"]
        self.assertEqual((r["median_net_difference"], r["sum_net_difference"], r["mean_net_difference"]),
                         (D(1), D(-4), "-1.333333"))
        r = pool(ms + [m("50.20", "4")])["per_candidate"]["c"]       # nets -10, +1, +2, +5: median 1.5
        self.assertEqual(r["median_net_difference"], D("1.5"))


# ------------------------------------------------- engine reports, synthetic tapes
def engine_report(warm, evals, **kw):
    rows = [("1w%02d" % (i + 1), "1", str(c)) for i, c in enumerate(warm)]
    rows += [("2e%02d" % (i + 1), str(o), str(c)) for i, (o, c) in enumerate(evals)]
    return json.loads(report_json(build_report(run_match(rows, "2e01", **kw), {"file_name": "synthetic.csv",
                                                                                 "file_sha256": "f" * 64}, "test")))


MAIN_WARM = [50, 51, 52, 53, 54, 55, 54, 53, 52, 51, 52]
MAIN_EVALS = [(52, 53), (54, 56), (57, 56), (55, 54), (53, 50), (49, 51)]
FLIP_WARM = [20] * 10 + [21]
FLIP_EVALS = [(21, 19), (19, 17), (17, 18), (18, 20)]


class EngineReports(unittest.TestCase):
    def test_main_synthetic_tape(self):
        # fills (see tests/test_arena.py): B&H 10@52 -> 51 ; momentum 10@52 -> 55 ; sma 10@54 -> 53 ; breakout 10@57 -> 49
        a = analyse_report(engine_report(MAIN_WARM, MAIN_EVALS))
        e = a["entrants"]
        self.assertEqual([e[k]["gross_pnl"] for k in ("buy_and_hold", "momentum1", "sma5", "breakout10")],
                         [D(-10), D(30), D(-10), D(-80)])
        self.assertEqual([e[k]["net_pnl"] for k in ("buy_and_hold", "momentum1", "sma5", "breakout10")],
                         [D(-12), D(28), D(-12), D(-82)])
        self.assertTrue(all(e[k]["orders"] == 2 and e[k]["fees"] == D(2) for k in e))
        p = a["paired"]
        self.assertEqual([(p[c]["gross_difference"], p[c]["extra_orders"], p[c]["incremental_fees"], p[c]["net_difference"])
                          for c in CANDS], [(D(40), 0, D(0), D(40)), (D(0), 0, D(0), D(0)), (D(-70), 0, D(0), D(-70))])
        self.assertTrue(all(p[c]["break_even"]["kind"] == "fee_neutral" for c in CANDS))
        self.assertEqual(a["notes"], [])

    def test_same_fill_break_even_matches_the_engine_when_fills_do_not_change(self):
        # Flip tape, cap 1. momentum: -21 +19 -18 +20 = 0 gross on 4 orders; B&H: -21 +20 = -1 on 2 orders.
        # gross difference +1.00, 2 extra orders: break-even 0.50.
        for fee, outcome, net in (("0", "above", "1"), ("0.50", "tie", "0"), ("1", "below", "-1")):
            a = analyse_report(engine_report(FLIP_WARM, FLIP_EVALS, cap=1, fee=fee))
            p = a["paired"]["momentum1"]
            self.assertEqual((p["gross_difference"], p["extra_orders"]), (D(1), 2), fee)   # same fills at every fee
            self.assertEqual((p["outcome"], p["net_difference"]), (outcome, D(net)), fee)
            self.assertEqual((p["break_even"]["fee"], p["break_even"]["fee_exact"]), ("0.500000", "1/2"), fee)
            self.assertEqual(a["notes"], [])                       # cash never limited a fill here

    def test_no_fill_candidates_against_a_winning_benchmark(self):
        # closes 20, 20, then 25: every candidate only turns long at the last close, which never fills.
        # B&H: 10 @ 20 -> 10 @ 25 = +50 gross, 2 orders. Candidates: 0. Difference -50 with 2 fewer orders:
        # -50 + 2F ties at F = 25.
        warm, evals = [20] * 11, [(20, 20), (20, 20), (25, 25)]
        a = analyse_report(engine_report(warm, evals))
        for c in CANDS:
            p = a["paired"][c]
            self.assertEqual((a["entrants"][c]["orders"], p["gross_difference"], p["extra_orders"],
                              p["incremental_fees"], p["net_difference"]), (0, D(-50), -2, D(-2), D(-48)))
            self.assertEqual((p["break_even"]["kind"], p["break_even"]["fee"]), ("ahead_above_fee", "25.000000"))
        # the engine agrees at fees 24, 25 and 26 (cash is ample, so the benchmark's fills do not change)
        for fee, outcome in (("24", "below"), ("25", "tie"), ("26", "above")):
            self.assertEqual(analyse_report(engine_report(warm, evals, fee=fee))["paired"]["momentum1"]["outcome"],
                             outcome, fee)

    def test_fee_changes_affordability_so_same_fill_is_not_a_counterfactual(self):
        # cash 100, cap 10, one session open 30, close 31.
        # fee 1: B&H buys (100-1)/30 -> 3 shares, sells 3 @ 31: gross +3.00, fees 2, net +1.00.
        # Candidates do nothing: gross difference -3.00, 2 fewer orders -> same-fill tie at fee 1.50.
        warm, evals = [20] * 11, [(30, 31)]
        a = analyse_report(engine_report(warm, evals, cash="100"))
        b = a["entrants"]["buy_and_hold"]
        self.assertEqual((b["shares_bought"], b["gross_pnl"], b["net_pnl"], b["sizing_limited_by_cash"]),
                         (3, D(3), D(1), True))
        self.assertEqual(a["paired"]["momentum1"]["break_even"]["fee"], "1.500000")
        self.assertEqual(len(a["notes"]), 1)
        self.assertIn("buy_and_hold", a["notes"][0])
        self.assertIn("different fee could have changed these fills", a["notes"][0])
        # fee 11: (100-11)/30 -> only 2 shares. The fills themselves changed: gross +2.00, not +3.00.
        # So "these fills at fee 11" (3 - 22 = -19) is not what really happens (2 - 22 = -20).
        hi = analyse_report(engine_report(warm, evals, cash="100", fee="11"))["entrants"]["buy_and_hold"]
        self.assertEqual((hi["shares_bought"], hi["gross_pnl"], hi["net_pnl"]), (2, D(2), D(-20)))

    def test_unfilled_entry_is_flagged_as_cash_limited(self):
        # cash 30: e01 open 30 cannot fill (29 < 30); e02 open 29 buys 1; liquidated 1 @ 32.
        a = analyse_report(engine_report([20] * 11, [(30, 30), (29, 32)], cash="30"))
        self.assertTrue(a["entrants"]["buy_and_hold"]["sizing_limited_by_cash"])
        self.assertEqual(a["entrants"]["buy_and_hold"]["gross_pnl"], D(3))


# ------------------------------------------------------------ refusing bad inputs
class BadReports(unittest.TestCase):
    def good(self):
        return hand_report({"buy_and_hold": BENCH,
                            "busy": trip(14, "50.00", "50.70") + trip(16, "51.00", "50.80")})

    def refused(self, rep, needle):
        with self.assertRaises(InputProblem) as cm:
            analyse_report(rep, "x.json")
        self.assertIn(needle, str(cm.exception))

    def test_the_untouched_report_is_accepted(self):
        analyse_report(self.good())

    def test_ledger_and_leaderboard_mismatches(self):
        r = self.good(); r["entrants"]["busy"]["fills"][1]["cash_after"] = "10006.01"
        self.refused(r, "recorded cash_after 10006.01, ledger gives 10005.00")
        r = self.good(); r["entrants"]["busy"]["fills"][0]["held_after"] = 9
        self.refused(r, "held_after")
        r = self.good(); r["entrants"]["busy"]["fills"][2]["price"] = "51.01"
        self.refused(r, "cash_after")
        r = self.good(); r["leaderboard"][0]["ending_equity"] = "10001.01"
        self.refused(r, "leaderboard ending_equity")
        r = self.good(); [x for x in r["leaderboard"] if x["id"] == "busy"][0]["net_profit"] = "9.00"
        self.refused(r, "leaderboard net_profit")
        r = self.good(); [x for x in r["leaderboard"] if x["id"] == "busy"][0]["fees_paid"] = "3"
        self.refused(r, "leaderboard fees_paid")
        r = self.good(); [x for x in r["leaderboard"] if x["id"] == "busy"][0]["fills"] = 5
        self.refused(r, "counts 5 fills")
        r = self.good(); [x for x in r["leaderboard"] if x["id"] == "busy"][0]["vs_benchmark_dollars"] = "9.99"
        self.refused(r, "vs_benchmark_dollars")
        r = self.good(); [x for x in r["leaderboard"] if x["id"] == "busy"][0]["vs_benchmark"] = "below"
        self.refused(r, "leaderboard says 'below'")
        r = self.good(); r["leaderboard"].reverse()
        self.refused(r, "ranks do not follow ending equity")
        r = self.good(); r["beat_benchmark"] = []
        self.refused(r, "beat_benchmark")
        r = self.good(); r["fill_audit"].pop()
        self.refused(r, "fill_audit")

    def test_ledger_rules(self):
        r = self.good(); r["entrants"]["busy"]["fills"].pop()                # last sale missing
        self.refused(r, "ends holding 10 shares")
        r = self.good(); r["entrants"]["busy"]["fills"][1]["qty"] = 11
        self.refused(r, "sells 11 with only 10 held")
        r = self.good(); r["entrants"]["busy"]["fills"][0]["fee"] = "0.50"
        self.refused(r, "differs from the report's fee per filled order")
        r = self.good(); r["entrants"]["busy"]["fills"][0]["side"] = "short"
        self.refused(r, "side must be")
        r = self.good(); r["entrants"]["busy"]["fills"][1]["date"] = "2031-01-01"
        self.refused(r, "before the previous fill")
        r = self.good(); r["entrants"]["busy"]["fills"][0]["entrant"] = "sma5"
        self.refused(r, "belongs to")
        r = hand_report({"buy_and_hold": BENCH, "busy": trip(14, "50.00", "50.70")}, cash="400")   # 500 + 1 > 400
        self.refused(r, "no borrowing")

    def test_malformed_values_and_structure(self):
        r = self.good(); r["entrants"]["busy"]["fills"][0]["price"] = 50.0          # a float, not text
        self.refused(r, "plain decimal text")
        r = self.good(); r["entrants"]["busy"]["fills"][0]["price"] = "5e1"
        self.refused(r, "plain decimal text")
        r = self.good(); r["entrants"]["busy"]["fills"][0]["qty"] = "10"
        self.refused(r, "whole number")
        r = self.good(); r["entrants"]["busy"]["fills"][0]["qty"] = True
        self.refused(r, "whole number")
        r = self.good(); del r["entrants"]["busy"]["fills"]
        self.refused(r, "missing 'fills'")
        r = self.good(); del r["entrants"]["busy"]
        self.refused(r, "leaderboard lists")
        r = self.good(); del r["manifest"]["parameters"]["initial_cash"]
        self.refused(r, "initial_cash")
        r = self.good(); r["schema"] = "something/else"
        self.refused(r, "is not an arena report")
        r = self.good(); r["leaderboard"][0]["role"] = r["leaderboard"][1]["role"] = "benchmark"
        self.refused(r, "exactly one benchmark")
        r = self.good(); r["leaderboard"].append(dict(r["leaderboard"][0]))
        self.refused(r, "appears twice")
        self.refused([1, 2], "not a JSON object")


# --------------------------------------------------------------- files and CLI
class Files(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.dir = os.path.join(self._dir.name, "results")
        os.mkdir(self.dir)
        self.out = os.path.join(self._dir.name, "attribution.json")
        # X: busy +6.00 gross, 2 extra orders, net +4 ; Y: busy +2.00 gross, 6 extra orders, net -4
        self.write("X.json", hand_report({"buy_and_hold": BENCH, "busy": trip(14, "50.00", "50.60") + trip(16, "50.00", "50.00")},
                                         tape_sha="1" * 64, symbol="X"))
        self.write("Y.json", hand_report({"buy_and_hold": BENCH,
                                          "busy": trip(14, "50.00", "50.20") + trip(16, "50.00", "50.00")
                                          + trip(18, "50.00", "50.00") + trip(20, "50.00", "50.00")},
                                         tape_sha="2" * 64, symbol="Y"))

    def write(self, name, obj, folder=None):
        path = os.path.join(folder or self.dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(obj if isinstance(obj, str) else json.dumps(obj, sort_keys=True, indent=2) + "\n")
        return path

    def digests(self):
        out = {}
        for n in sorted(os.listdir(self.dir)):
            with open(os.path.join(self.dir, n), "rb") as f:
                out[n] = hashlib.sha256(f.read()).hexdigest()
        return out

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_folder_run_table_json_and_inputs_untouched(self):
        before = self.digests()
        code, out, err = self.cli(self.dir, "--json", self.out, "--expect", "2")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.digests(), before)
        for needle in ("reports read: 2 | valid: 2 | problems: 0", "same-fill, not a zero-fee counterfactual",
                       "ahead if fee < 3.0000", "ahead if fee < 0.3333", "Panel: 2 matches",
                       "1/0/1", "2/0/0", "ahead if fee < 1.0000", "Reading this table"):
            self.assertIn(needle, out)
        with open(self.out, "rb") as f:
            raw = f.read()
        self.assertNotIn(b"\r", raw)
        self.assertIn(hashlib.sha256(raw).hexdigest(), out)
        j = json.loads(raw.decode("utf-8"))
        self.assertEqual((j["schema"], j["method"], j["complete"], j["problems"]), (SCHEMA, "attribution-1", True, []))
        self.assertEqual([(i["file_name"], i["sha256"], i["status"]) for i in j["inputs"]],
                         [("X.json", before["X.json"], "ok"), ("Y.json", before["Y.json"], "ok")])
        self.assertEqual([m["id"] for m in j["matches"]], ["X", "Y"])
        self.assertEqual(j["matches"][0]["report_sha256"], before["X.json"])
        self.assertEqual(j["matches"][0]["paired"]["busy"]["net_difference"], "4.00")
        self.assertEqual(j["panel"]["per_candidate"]["busy"]["pooled_break_even"]["fee"], "1.000000")
        self.assertEqual(j["panel"]["per_candidate"]["busy"]["sum_gross_difference"], "8.00")

    def test_same_inputs_give_the_same_bytes_and_a_rerun_may_replace_its_own_output(self):
        self.cli(self.dir, "--json", self.out)
        with open(self.out, "rb") as f:
            first = f.read()
        code, _, _ = self.cli(os.path.join(self.dir, "Y.json"), os.path.join(self.dir, "X.json"), "--json", self.out)
        self.assertEqual(code, 0)                                   # files named one by one, other order
        with open(self.out, "rb") as f:
            self.assertEqual(f.read(), first)
        self.assertEqual(to_json(run([self.dir])).encode("utf-8"), first)

    def test_one_bad_file_stops_the_whole_panel(self):
        with open(os.path.join(self.dir, "Y.json"), encoding="utf-8") as f:
            bad = json.load(f)
        bad["entrants"]["busy"]["fills"][1]["cash_after"] = "1.00"
        self.write("Z.json", bad)
        self.write("notes.json", "{not json")
        code, out, err = self.cli(self.dir, "--json", self.out)
        self.assertEqual(code, 1)
        self.assertIn("PROBLEM  Z.json", out)
        self.assertIn("PROBLEM  notes.json: not valid JSON", out)
        self.assertIn("No attribution is shown", out)
        self.assertNotIn("Panel", out)
        self.assertNotIn("ahead if fee", out)
        self.assertIn("No attribution was produced.", err)
        self.assertFalse(os.path.exists(self.out))

    def test_allow_partial_is_loud_and_exits_2(self):
        self.write("notes.json", "{not json")
        code, out, _ = self.cli(self.dir, "--json", self.out, "--allow-partial")
        self.assertEqual(code, 2)
        self.assertIn("PARTIAL RESULT", out)
        self.assertIn("PARTIAL panel: 2 matches", out)
        with open(self.out, "rb") as f:
            j = json.loads(f.read().decode("utf-8"))
        self.assertEqual((j["complete"], j["partial"]), (False, True))
        self.assertEqual([(i["file_name"], i["status"]) for i in j["inputs"]],
                         [("X.json", "ok"), ("Y.json", "ok"), ("notes.json", "excluded")])
        self.assertIn("not valid JSON", j["inputs"][2]["problem"])

    def test_missing_extra_and_mismatched_reports_against_a_panel_list(self):
        spec = {"matches": [{"id": "X", "sha256": "1" * 64, "holdout_start": "2031-01-14", "symbol": "X"},
                            {"id": "Y", "sha256": "2" * 64, "holdout_start": "2031-01-14", "symbol": "Y"}]}
        listing = self.write("inputs.json", spec, self._dir.name)
        self.assertEqual(self.cli(self.dir, "--inputs", listing)[0], 0)
        spec["matches"].append({"id": "W", "sha256": "3" * 64})
        code, out, _ = self.cli(self.dir, "--inputs", self.write("inputs.json", spec, self._dir.name))
        self.assertEqual(code, 1)
        self.assertIn("PROBLEM  W: listed in inputs.json but no valid report was supplied", out)
        self.assertNotIn("Panel", out)
        spec["matches"] = spec["matches"][:1]
        code, out, _ = self.cli(self.dir, "--inputs", self.write("inputs.json", spec, self._dir.name))
        self.assertEqual(code, 1)
        self.assertIn("PROBLEM  Y: report supplied but not listed", out)
        spec["matches"] = [{"id": "X", "sha256": "9" * 64, "holdout_start": "2031-01-15", "symbol": "Q"},
                           {"id": "Y", "sha256": "2" * 64}]
        code, out, _ = self.cli(self.dir, "--inputs", self.write("inputs.json", spec, self._dir.name))
        self.assertEqual(code, 1)
        for needle in ("input tape sha256", "holdout start", "symbol is 'X', the panel list says 'Q'"):
            self.assertIn(needle, out)

    # ---- panel list: identity fields are mandatory, optional fields are verified when present
    GOOD_LIST = [{"id": "X", "sha256": "1" * 64, "holdout_start": "2031-01-14", "symbol": "X",
                  "end": "2031-01-20", "rows": 16, "csv": "tapes/hand.csv"},      # 11 warm-up + 5 evaluation rows
                 {"id": "Y", "sha256": "2" * 64, "holdout_start": "2031-01-14", "symbol": "Y",
                  "end": "2031-01-20", "rows": 16, "csv": "tapes\\hand.csv"}]

    def with_list(self, change):
        import copy
        entries = copy.deepcopy(self.GOOD_LIST)
        change(entries)
        listing = self.write("inputs.json", {"matches": entries}, self._dir.name)
        before = self.digests()
        code, out, err = self.cli(self.dir, "--inputs", listing, "--expect", "2", "--json", self.out)
        self.assertEqual(self.digests(), before)
        return code, out

    def test_full_panel_list_is_accepted(self):
        code, out = self.with_list(lambda e: None)
        self.assertEqual(code, 0)
        self.assertIn("problems: 0", out)

    def test_optional_fields_may_be_left_out_entirely(self):
        def drop(e):
            for k in ("end", "rows", "csv"):
                del e[0][k]
        self.assertEqual(self.with_list(drop)[0], 0)

    def stops(self, change, needle):
        if os.path.exists(self.out):
            os.remove(self.out)
        code, out = self.with_list(change)
        self.assertEqual(code, 1, needle)
        self.assertIn(needle, out)
        self.assertIn("No attribution is shown", out)
        self.assertNotIn("Panel", out)
        self.assertFalse(os.path.exists(self.out))

    def test_null_sha_wrong_end_wrong_rows(self):
        self.stops(lambda e: e[0].update(sha256=None), "required field 'sha256' must be non-empty text, got None")
        self.stops(lambda e: e[0].update(end="2099-12-31"),
                   "last evaluation session is '2031-01-20', the panel list says '2099-12-31'")
        self.stops(lambda e: e[0].update(rows=3),
                   "warm-up plus evaluation session count is 16, the panel list says 3")

    def test_identity_fields_are_mandatory_and_typed(self):
        for key in ("sha256", "holdout_start", "symbol"):
            self.stops(lambda e, k=key: e[0].pop(k), "required field %r is missing" % key)
            for bad in (None, "", "   ", 5, True, ["x"], " padded "):
                self.stops(lambda e, k=key, b=bad: e[0].update({k: b}), "required field %r must be non-empty text" % key)
        self.stops(lambda e: e[0].pop("id"), "required field 'id' is missing")
        self.stops(lambda e: e[0].update(id=""), "required field 'id' must be non-empty text")
        self.stops(lambda e: e[0].update(id=7), "required field 'id' must be non-empty text")
        self.stops(lambda e: e[0].update(sha256="1" * 63), "'sha256' must be 64 lowercase hex characters")
        self.stops(lambda e: e[0].update(sha256="A" * 64), "'sha256' must be 64 lowercase hex characters")
        self.stops(lambda e: e[0].update(holdout_start="14/01/2031"), "'holdout_start' must be YYYY-MM-DD")
        self.stops(lambda e: e.append(dict(e[0])), "id listed twice")
        self.stops(lambda e: e.__setitem__(0, "X"), "entry is not an object")

    def test_identity_values_must_match_the_report(self):
        self.stops(lambda e: e[0].update(sha256="9" * 64), "input tape sha256 is")
        self.stops(lambda e: e[0].update(holdout_start="2031-01-15"),
                   "holdout start is '2031-01-14', the panel list says '2031-01-15'")
        self.stops(lambda e: e[0].update(symbol="Q"), "symbol is 'X', the panel list says 'Q'")

    def test_optional_fields_are_checked_when_supplied(self):
        self.stops(lambda e: e[0].update(end=None), "'end' must be a YYYY-MM-DD date when supplied, got None")
        self.stops(lambda e: e[0].update(end="soon"), "'end' must be a YYYY-MM-DD date when supplied")
        self.stops(lambda e: e[0].update(rows=None), "'rows' must be a whole number of at least 1 when supplied")
        self.stops(lambda e: e[0].update(rows="16"), "'rows' must be a whole number")
        self.stops(lambda e: e[0].update(rows=16.0), "'rows' must be a whole number")
        self.stops(lambda e: e[0].update(rows=True), "'rows' must be a whole number")
        self.stops(lambda e: e[0].update(rows=0), "'rows' must be a whole number")
        self.stops(lambda e: e[0].update(rows=17), "warm-up plus evaluation session count is 16, the panel list says 17")
        self.stops(lambda e: e[0].update(csv=None), "'csv' must be a file path when supplied")
        self.stops(lambda e: e[0].update(csv="tapes/"), "'csv' must be a file path when supplied")
        self.stops(lambda e: e[0].update(csv="tapes/other.csv"),
                   "tape file name is 'hand.csv', the panel list says 'other.csv'")
        self.stops(lambda e: e[0].update(csv="tapes/HAND.csv"), "tape file name is 'hand.csv'")

    def test_a_list_that_is_not_a_panel_list(self):
        for body in ({"matches": []}, {"matches": "X"}, {}, [1], {"matches": None}):
            listing = self.write("inputs.json", body, self._dir.name)
            code, out, _ = self.cli(self.dir, "--inputs", listing)
            self.assertEqual(code, 1)
            self.assertIn("non-empty 'matches' list", out)
        listing = self.write("inputs.json", "{broken", self._dir.name)
        self.assertEqual(self.cli(self.dir, "--inputs", listing)[0], 1)

    def test_expected_count(self):
        code, out, _ = self.cli(self.dir, "--expect", "3")
        self.assertEqual(code, 1)
        self.assertIn("expected 3 valid reports, found 2", out)

    def test_the_same_match_twice_is_refused(self):
        shutil.copy(os.path.join(self.dir, "X.json"), os.path.join(self.dir, "X-copy.json"))
        code, out, _ = self.cli(self.dir)
        self.assertEqual(code, 1)
        self.assertIn("counting it twice would double-weight", out)

    def test_missing_path_empty_folder_and_no_reports(self):
        self.assertEqual(self.cli(os.path.join(self.dir, "nope.json"))[0], 1)
        empty = os.path.join(self._dir.name, "empty")
        os.mkdir(empty)
        code, out, _ = self.cli(empty)
        self.assertEqual(code, 1)
        self.assertIn("folder holds no .json files", out)

    def test_output_cannot_damage_or_pollute_the_inputs(self):
        before = self.digests()
        other = self.write("keep.json", {"mine": 1}, self._dir.name)
        for target, needle in ((os.path.join(self.dir, "X.json"), "names an input file"),
                               (os.path.join(self.dir, "x.JSON"), "names an input file"),
                               (os.path.join(self.dir, "attribution.json"), "inside the reports folder"),
                               (other, "is not an attribution report"),
                               (self._dir.name, "is a folder")):
            code, out, err = self.cli(self.dir, "--json", target)
            self.assertEqual((code, out), (1, ""), target)
            self.assertIn(needle, err)
        self.assertEqual(self.digests(), before)
        with open(other) as f:
            self.assertEqual(json.load(f), {"mine": 1})
        listing = self.write("inputs.json", {"matches": [{"id": "X"}, {"id": "Y"}]}, self._dir.name)
        code, _, err = self.cli(self.dir, "--inputs", listing, "--json", listing)
        self.assertEqual(code, 1)
        self.assertIn("names an input file", err)

    def test_an_attribution_report_in_the_folder_is_a_problem_not_a_match(self):
        self.cli(self.dir, "--json", self.out)
        shutil.copy(self.out, os.path.join(self.dir, "attribution.json"))
        code, out, _ = self.cli(self.dir)
        self.assertEqual(code, 1)
        self.assertIn("is not an arena report", out)

    def test_single_file(self):
        code, out, _ = self.cli(os.path.join(self.dir, "X.json"))
        self.assertEqual(code, 0)
        self.assertIn("Panel: 1 matches", out)

    def test_replay_refuses_reports_the_installed_engine_did_not_make(self):
        code, out, _ = self.cli(self.dir, "--replay-tapes", self._dir.name)
        self.assertEqual(code, 1)
        self.assertIn("cannot be replayed with this engine", out)
        self.assertEqual(self.cli(self.dir, "--replay-tapes", os.path.join(self._dir.name, "no-such"))[0], 1)

    def test_replay_of_a_real_engine_report(self):
        from paperarena import __version__
        from paperarena.arena import run_file
        fixture = os.path.join(PACKAGE_DIR, "fixtures", "arena-synthetic.csv")
        folder = os.path.join(self._dir.name, "real")
        os.mkdir(folder)
        text = report_json(run_file(fixture, "2031-01-14", engine_version=__version__))
        self.write("synthetic.json", text, folder)
        code, out, _ = self.cli(folder, "--replay-tapes", os.path.join(PACKAGE_DIR, "fixtures"))
        self.assertEqual(code, 0)
        # an modified report that still reconciles is caught: it is no longer what the engine produces
        self.write("synthetic.json", text.replace('"winner_statement": "winner: momentum1"', '"winner_statement": "winner: sma5"'), folder)
        code, out, _ = self.cli(folder, "--replay-tapes", os.path.join(PACKAGE_DIR, "fixtures"))
        self.assertEqual(code, 1)
        self.assertIn("replay produced different bytes", out)
        tapes = os.path.join(self._dir.name, "tapes")
        os.mkdir(tapes)
        self.write("synthetic.json", text, folder)
        code, out, _ = self.cli(folder, "--replay-tapes", tapes)
        self.assertEqual(code, 1)
        self.assertIn("tape arena-synthetic.csv not found", out)


if __name__ == "__main__":
    unittest.main()

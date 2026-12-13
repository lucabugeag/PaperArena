"""Strategy arena (rules "arena-1"). Synthetic tapes only.

Every expected number here was worked out by hand from the rules in the
project request and is written out in the comments, so each test can be
checked with a pencil. No test derives an expected value from the engine.

Defaults unless a test says otherwise: $10,000 per entrant, cap 10 shares per
trade, $1 per filled order, 11 warm-up sessions.
"""
import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal

import paperarena
from paperarena import __version__
from paperarena.arena import (ORDER, SCHEMA, breakout10, build_report, momentum1, run_file, run_match,
                              report_json, sma5)
from paperarena.backtest import DataError
from paperarena.cli import main
from paperarena.core import EngineError

PACKAGE_DIR = os.path.dirname(paperarena.__file__)
FIXTURE = os.path.join(PACKAGE_DIR, "fixtures", "arena-synthetic.csv")


def D(x):
    return Decimal(str(x))


def tape(warm_closes, evals, warm_opens=None):
    """rows from 11 warm-up closes and [(open, close)] evaluation sessions.
    Dates are 1w01..1w11 then 2e01.. (written w11, e01 in comments) so they sort chronologically. Warm-up opens
    default to 1, a price at which any fill would be obvious."""
    assert len(warm_closes) == 11
    warm_opens = warm_opens or [1] * 11
    rows = [("1w%02d" % (i + 1), str(o), str(c)) for i, (o, c) in enumerate(zip(warm_opens, warm_closes))]
    rows += [("2e%02d" % (i + 1), str(o), str(c)) for i, (o, c) in enumerate(evals)]
    return rows


def report(rows, start="2e01", **kw):
    return build_report(run_match(rows, start, **kw), engine_version=__version__)


def board(rep):
    return {r["id"]: r for r in rep["leaderboard"]}


def fills(rep, eid):
    return [(f["date"], f["session"], f["side"], f["qty"], D(f["price"]), D(f["fee"]), D(f["cash_after"]))
            for f in rep["entrants"][eid]["fills"]]


def targets(rep, eid):
    return [(d["date"], d["target_for_next_open"]) for d in rep["entrants"][eid]["decisions"]]


# The main tape. Warm-up closes, then six evaluation sessions (open, close).
WARM = [50, 51, 52, 53, 54, 55, 54, 53, 52, 51, 52]
EVALS = [(52, 53), (54, 56), (57, 56), (55, 54), (53, 50), (49, 51)]
#
# Targets, worked by hand (M = momentum1, S = sma5, B = breakout10):
#  w11 close 52: M 52>51 long | S 5x52=260 vs 54+53+52+51+52=262 flat | B inside [50,55] keep flat
#  e01 close 53: M 53>52 long | S 265 vs 53+52+51+52+53=261 long     | B inside [51,55] keep flat
#  e02 close 56: M 56>53 long | S 280 vs 52+51+52+53+56=264 long     | B 56>55 long
#  e03 close 56: M equal flat | S 280 vs 51+52+53+56+56=268 long     | B 56 not above max 56, keep long
#  e04 close 54: M 54<56 flat | S 270 vs 52+53+56+56+54=271 flat     | B inside [51,56] keep long
#  e05 close 50: M 50<54 flat | S 250 vs 53+56+56+54+50=269 flat     | B 50 < min 51 flat
#  e06 close 51: M 51>50 long (last close: never fills)
#
# Cash, worked by hand:
#  buy_and_hold: e01 buy 10@52: 10000-520-1=9479; e06 close sell 10@51: 9479+510-1=9988
#  momentum1:    e01 buy 10@52: 9479;             e04 open sell 10@55: 9479+550-1=10028
#  sma5:         e02 buy 10@54: 10000-540-1=9459; e05 open sell 10@53: 9459+530-1=9988
#  breakout10:   e03 buy 10@57: 10000-570-1=9429; e06 open sell 10@49: 9429+490-1=9918


class MainTape(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rep = report(tape(WARM, EVALS))

    def test_targets_at_each_decision_close(self):
        days = ["1w11", "2e01", "2e02", "2e03", "2e04", "2e05", "2e06"]
        want = {
            "buy_and_hold": ["long"] * 7,
            "momentum1": ["long", "long", "long", "flat", "flat", "flat", "long"],
            "sma5": ["flat", "long", "long", "long", "flat", "flat", None],
            "breakout10": ["flat", "flat", "long", "long", "long", "flat", None],
        }
        for eid, seq in want.items():
            got = targets(self.rep, eid)
            self.assertEqual([d for d, _ in got], days)          # first decision is the LAST warm-up close
            for (day, t), w in zip(got, seq):
                if w is not None:
                    self.assertEqual(t, w, "%s at %s" % (eid, day))

    def test_fills_happen_at_the_next_open_with_exact_cash(self):
        self.assertEqual(fills(self.rep, "buy_and_hold"), [
            ("2e01", "open", "buy", 10, D(52), D(1), D(9479)),
            ("2e06", "close", "sell", 10, D(51), D(1), D(9988))])
        self.assertEqual(fills(self.rep, "momentum1"), [
            ("2e01", "open", "buy", 10, D(52), D(1), D(9479)),     # decided at w11 close
            ("2e04", "open", "sell", 10, D(55), D(1), D(10028))])  # decided at e03 close (equal close = flat)
        self.assertEqual(fills(self.rep, "sma5"), [
            ("2e02", "open", "buy", 10, D(54), D(1), D(9459)),     # decided at e01 close
            ("2e05", "open", "sell", 10, D(53), D(1), D(9988))])   # decided at e04 close
        self.assertEqual(fills(self.rep, "breakout10"), [
            ("2e03", "open", "buy", 10, D(57), D(1), D(9429)),     # decided at e02 close
            ("2e06", "open", "sell", 10, D(49), D(1), D(9918))])   # decided at e05 close

    def test_leaderboard_ranks_ties_and_benchmark_comparison(self):
        b = board(self.rep)
        self.assertEqual([r["id"] for r in self.rep["leaderboard"]],
                         ["momentum1", "buy_and_hold", "sma5", "breakout10"])
        self.assertEqual([r["rank"] for r in self.rep["leaderboard"]], [1, 2, 2, 4])
        self.assertEqual(b["buy_and_hold"]["tied_with"], ["sma5"])
        self.assertEqual(b["sma5"]["tied_with"], ["buy_and_hold"])
        self.assertEqual({k: D(v["ending_equity"]) for k, v in b.items()},
                         {"momentum1": D(10028), "buy_and_hold": D(9988), "sma5": D(9988), "breakout10": D(9918)})
        # dollars vs benchmark: 10028-9988=40, 0, 9918-9988=-70; points = dollars / 10000 x 100
        self.assertEqual([D(b[k]["vs_benchmark_dollars"]) for k in ORDER], [D(0), D(40), D(0), D(-70)])
        self.assertEqual([D(b[k]["vs_benchmark_pct_points"]) for k in ORDER], [D(0), D("0.4"), D(0), D("-0.7")])
        self.assertEqual([b[k]["vs_benchmark"] for k in ORDER], ["benchmark", "above", "tie", "below"])
        self.assertEqual([D(b[k]["net_return_pct"]) for k in ORDER], [D("-0.12"), D("0.28"), D("-0.12"), D("-0.82")])
        self.assertEqual([D(b[k]["net_profit"]) for k in ORDER], [D(-12), D(28), D(-12), D(-82)])
        self.assertEqual([(b[k]["fills"], D(b[k]["fees_paid"])) for k in ORDER], [(2, D(2))] * 4)
        self.assertEqual(self.rep["winners"], ["momentum1"])
        self.assertEqual(self.rep["leaders"], ["momentum1"])
        self.assertEqual(self.rep["winner_statement"], "winner: momentum1")

    def test_equity_at_closes_and_max_drawdown(self):
        # equity marked at each close (cash + shares x close); the last point is after liquidation
        want = {
            "buy_and_hold": [10009, 10039, 10039, 10019, 9979, 9988],   # 9479 + 10 x close; last 9988
            "momentum1": [10009, 10039, 10039, 10028, 10028, 10028],
            "sma5": [10000, 10019, 10019, 9999, 9988, 9988],          # 9459 + 10 x close while held
            "breakout10": [10000, 10000, 9989, 9969, 9929, 9918],     # 9429 + 10 x close while held
        }
        for eid, seq in want.items():
            self.assertEqual([D(p["equity"]) for p in self.rep["entrants"][eid]["equity_at_closes"]],
                             [D(x) for x in seq], eid)
        b = board(self.rep)
        # largest fall from the running high, the series starting at 10000:
        #  buy_and_hold 10039 -> 9979 = 60/10039 ; momentum1 10039 -> 10028 = 11/10039
        #  sma5 10019 -> 9988 = 31/10019        ; breakout10 10000 -> 9918 = 82/10000
        for eid, num, den in (("buy_and_hold", 60, 10039), ("momentum1", 11, 10039), ("sma5", 31, 10019),
                              ("breakout10", 82, 10000)):
            want_pct = (D(num) * 100 / D(den)).quantize(D("0.000001"))
            self.assertEqual(D(b[eid]["max_drawdown_pct"]), want_pct, eid)
        self.assertEqual(b["buy_and_hold"]["max_drawdown"]["peak_at"], "2e02")
        self.assertEqual(b["buy_and_hold"]["max_drawdown"]["trough_at"], "2e05")
        self.assertEqual(b["breakout10"]["max_drawdown"]["peak_at"], "initial cash")
        last = self.rep["entrants"]["buy_and_hold"]["equity_at_closes"][-1]
        self.assertEqual(D(last["equity_marked_before_liquidation"]), D(9989))   # 9479 + 510, before the $1 fee
        self.assertTrue(last["after_liquidation"])

    def test_no_fills_or_equity_points_in_warm_up(self):
        for eid in ORDER:
            e = self.rep["entrants"][eid]
            self.assertTrue(all(f["date"].startswith("2e") for f in e["fills"]))
            self.assertEqual([p["date"] for p in e["equity_at_closes"]], ["2e%02d" % i for i in range(1, 7)])
        # warm-up opens do not matter at all: a wildly different set gives the same report
        other = report(tape(WARM, EVALS, warm_opens=[7, 9999, 3, 800, 1, 1, 60, 60, 60, 60, 60]))
        self.assertEqual(other["leaderboard"], self.rep["leaderboard"])
        self.assertEqual(other["fill_audit"], self.rep["fill_audit"])

    def test_last_close_target_is_recorded_but_never_fills(self):
        last = self.rep["entrants"]["momentum1"]["decisions"][-1]
        self.assertEqual((last["date"], last["target_for_next_open"], last["executable"]), ("2e06", "long", False))
        self.assertEqual(len(fills(self.rep, "momentum1")), 2)

    def test_rows_before_the_eleven_warm_up_sessions_are_not_used(self):
        rows = [("0a01", "500", "500"), ("0a02", "5", "5")] + tape(WARM, EVALS)
        rep = report(rows)
        self.assertEqual(rep["leaderboard"], self.rep["leaderboard"])
        self.assertEqual(rep["manifest"]["date_bounds"]["sessions_before_warmup_not_used"], 2)
        self.assertEqual(rep["manifest"]["date_bounds"]["warmup_first_session"], "1w01")
        self.assertEqual(rep["manifest"]["used_rows_sha256"], self.rep["manifest"]["used_rows_sha256"])


class NoLookAhead(unittest.TestCase):
    def strip(self, d):
        return {k: v for k, v in d.items() if k not in ("executable", "note")}

    def test_prefix_invariance(self):
        """Cutting the tape after session k changes nothing decided or filled
        up to k. Only the compulsory liquidation moves to the new last close."""
        full = report(tape(WARM, EVALS))
        for k in range(1, len(EVALS)):
            cut = report(tape(WARM, EVALS[:k]))
            days = ["2e%02d" % i for i in range(1, k + 1)]
            for eid in ORDER:
                f, c = full["entrants"][eid], cut["entrants"][eid]
                self.assertEqual([self.strip(d) for d in c["decisions"]],
                                 [self.strip(d) for d in f["decisions"][:k + 1]], (eid, k))
                self.assertEqual([x for x in c["fills"] if x["session"] == "open"],
                                 [x for x in f["fills"] if x["session"] == "open" and x["date"] in days], (eid, k))
                self.assertEqual(c["equity_at_closes"][:-1], f["equity_at_closes"][:k - 1], (eid, k))
                self.assertEqual(c["equity_at_closes"][-1]["equity_marked_before_liquidation"],
                                 f["equity_at_closes"][k - 1]["equity"], (eid, k))

    def test_changing_the_future_does_not_change_the_past(self):
        base = report(tape(WARM, EVALS))
        for k in range(1, len(EVALS)):
            wild = EVALS[:k] + [(o * 3 + 7, c * 5 + 1) for o, c in EVALS[k:]]
            alt = report(tape(WARM, wild))
            days = ["2e%02d" % i for i in range(1, k + 1)]
            for eid in ORDER:
                f, a = base["entrants"][eid], alt["entrants"][eid]
                self.assertEqual(a["decisions"][:k + 1], f["decisions"][:k + 1], (eid, k))
                self.assertEqual([x for x in a["fills"] if x["date"] in days],
                                 [x for x in f["fills"] if x["date"] in days], (eid, k))
                self.assertEqual(a["equity_at_closes"][:k], f["equity_at_closes"][:k], (eid, k))

    def test_a_decision_uses_the_close_not_the_same_day_open_and_fills_one_open_later(self):
        # e01 opens at 90, far above every close. Rules read closes only: momentum goes flat at
        # the e01 close because 51 < 52 (the w11 close), and exits at the e02 open, not earlier.
        rows = tape(WARM, [(90, 51), (50, 50)])
        rep = report(rows)
        self.assertEqual(targets(rep, "momentum1"), [("1w11", "long"), ("2e01", "flat"), ("2e02", "flat")])
        self.assertEqual(fills(rep, "momentum1"), [
            ("2e01", "open", "buy", 10, D(90), D(1), D(9099)),      # 10000 - 900 - 1
            ("2e02", "open", "sell", 10, D(50), D(1), D(9598))])    # 9099 + 500 - 1


class RuleDefinitions(unittest.TestCase):
    """The three rules as pure functions of the closes seen so far."""

    def c(self, *xs):
        return tuple(D(x) for x in xs)

    def test_momentum1_equal_is_flat(self):
        self.assertTrue(momentum1(self.c(10, 11), False)[0])
        self.assertFalse(momentum1(self.c(10, 10), True)[0])      # equal: flat even if it was long
        self.assertFalse(momentum1(self.c(10, 9), True)[0])
        self.assertTrue(momentum1(self.c(99, 1, 10, "10.01"), False)[0])   # only the last two matter

    def test_sma5_includes_latest_close_and_equal_is_flat(self):
        self.assertFalse(sma5(self.c(10, 10, 10, 10, 10), True)[0])        # close = mean: flat
        # mean of 8,9,10,11,12 is 10; latest 12 > 10: long
        self.assertTrue(sma5(self.c(8, 9, 10, 11, 12), False)[0])
        # 14,14,14,14,10: mean 13.2 > 10: flat
        self.assertFalse(sma5(self.c(14, 14, 14, 14, 10), True)[0])
        # the latest close is inside the window: 10,10,10,10,12.5 -> mean 10.5 < 12.5 long
        self.assertTrue(sma5(self.c(10, 10, 10, 10, "12.5"), False)[0])
        # and it pulls the mean: 10,10,10,10,5 -> mean 9 > 5 flat
        self.assertFalse(sma5(self.c(10, 10, 10, 10, 5), True)[0])
        # six closes: the first is ignored. 1000,2,2,2,2,2 -> mean 2 = close: flat
        self.assertFalse(sma5(self.c(1000, 2, 2, 2, 2, 2), True)[0])
        # one cent: 1,1,1,1,1.01 -> 5.05 > 5.01 long, exact with no rounding
        self.assertTrue(sma5(self.c(1, 1, 1, 1, "1.01"), False)[0])

    def test_breakout10_strict_and_retains(self):
        ten = [10, 11, 12, 13, 14, 15, 14, 13, 12, 11]           # max 15, min 10
        for prev in (True, False):
            self.assertTrue(breakout10(self.c(*ten, "15.01"), prev)[0])     # strictly above all ten
            self.assertFalse(breakout10(self.c(*ten, "9.99"), prev)[0])     # strictly below all ten
            self.assertEqual(breakout10(self.c(*ten, 15), prev)[0], prev)   # equal to the high: keep
            self.assertEqual(breakout10(self.c(*ten, 10), prev)[0], prev)   # equal to the low: keep
            self.assertEqual(breakout10(self.c(*ten, 12), prev)[0], prev)   # inside: keep
        # only the 10 PRECEDING closes count: an 11th-back close of 99 is ignored
        self.assertTrue(breakout10(self.c(99, *ten, 16), False)[0])

    def test_breakout10_starts_flat_and_is_not_walked_through_warm_up(self):
        # Warm-up rises to a new high at w06 (15) and then sits inside the range. Walking the rule
        # through warm-up would have switched it long at w06 and kept it long. The frozen rule
        # starts flat at w11, where 12 is inside [10, 15]: flat, so no entry at e01.
        warm = [10, 11, 12, 13, 14, 15, 14, 13, 12, 11, 12]
        rep = report(tape(warm, [(12, 12), (12, 12)]))
        self.assertEqual(targets(rep, "breakout10")[0], ("1w11", "flat"))
        self.assertEqual(fills(rep, "breakout10"), [])

    def test_breakout10_can_enter_at_the_first_open_from_the_last_warm_up_close(self):
        warm = [10] * 10 + [11]                                   # 11 > all ten preceding closes
        rep = report(tape(warm, [(11, 11), (11, 11)]))
        self.assertEqual(targets(rep, "breakout10")[0], ("1w11", "long"))
        self.assertEqual(fills(rep, "breakout10")[0], ("2e01", "open", "buy", 10, D(11), D(1), D(9889)))


class FlatTapeAndTies(unittest.TestCase):
    def test_all_closes_equal_candidates_never_trade_and_tie_above_the_benchmark(self):
        # every close 20: momentum equal = flat, sma equal = flat, breakout inside = stays flat.
        # buy_and_hold buys 10@20 and sells 10@20: 10000 - 200 - 1 + 200 - 1 = 9998.
        rep = report(tape([20] * 11, [(20, 20)] * 4))
        b = board(rep)
        self.assertEqual([(r["id"], r["rank"]) for r in rep["leaderboard"]],
                         [("momentum1", 1), ("sma5", 1), ("breakout10", 1), ("buy_and_hold", 4)])
        self.assertEqual(D(b["buy_and_hold"]["ending_equity"]), D(9998))
        for eid in ("momentum1", "sma5", "breakout10"):
            self.assertEqual(D(b[eid]["ending_equity"]), D(10000))
            self.assertEqual(b[eid]["fills"], 0)
            self.assertEqual(D(b[eid]["max_drawdown_pct"]), D(0))
            self.assertEqual(D(b[eid]["vs_benchmark_dollars"]), D(2))
            self.assertEqual(sorted(b[eid]["tied_with"]), sorted(x for x in ("momentum1", "sma5", "breakout10") if x != eid))
        self.assertEqual(rep["winners"], ["momentum1", "sma5", "breakout10"])
        self.assertEqual(rep["winner_statement"], "winners (tied): momentum1, sma5, breakout10")
        # benchmark drawdown: 10000 -> 9999 at the first close (9799 + 200), then 9998: 2/10000 = 0.02%
        self.assertEqual(D(b["buy_and_hold"]["max_drawdown_pct"]), D("0.02"))

    def test_benchmark_is_long_from_the_first_evaluation_open_whatever_warm_up_did(self):
        falling = [30, 29, 28, 27, 26, 25, 24, 23, 22, 21, 20]
        rep = report(tape(falling, [(19, 18), (17, 16)]))
        # 10000 - 190 - 1 = 9809 ; + 160 - 1 = 9968
        self.assertEqual(fills(rep, "buy_and_hold"), [
            ("2e01", "open", "buy", 10, D(19), D(1), D(9809)),
            ("2e02", "close", "sell", 10, D(16), D(1), D(9968))])
        for eid in ("momentum1", "sma5", "breakout10"):
            self.assertEqual(fills(rep, eid), [])
        self.assertEqual(rep["leaders"], ["momentum1", "sma5", "breakout10"])


# Fee flip tape, cap 1 share. Warm-up: ten closes of 20 then 21.
#  w11 close 21: M 21>20 long | S 105 > 20x4+21=101 long | B 21 > 20 long   -> all buy 1 @ 21 at e01
#  e01 (21, 19): M flat | S 95 < 20+20+20+21+19=100 flat | B 19 < 20 flat   -> all three sell 1 @ 19 at e02
#  e02 (19, 17): M flat | S flat | B flat
#  e03 (17, 18): M 18>17 long | S 90 < 20+21+19+17+18=95 flat | B inside keep flat -> M buys 1 @ 18 at e04
#  e04 (18, 20): last close; M is liquidated 1 @ 20; buy_and_hold is liquidated 1 @ 20
# Before fees: M -21+19-18+20 = 0 ; B&H -21+20 = -1 ; S and B -21+19 = -2
# Filled orders: M 4, B&H 2, S 2, B 2
FLIP_WARM = [20] * 10 + [21]
FLIP_EVALS = [(21, 19), (19, 17), (17, 18), (18, 20)]


class FeeFlips(unittest.TestCase):
    def run_fee(self, fee):
        return report(tape(FLIP_WARM, FLIP_EVALS), cap=1, fee=fee)

    def test_fee_zero_momentum_beats_the_benchmark_by_one_dollar(self):
        rep = self.run_fee("0")
        b = board(rep)
        self.assertEqual([D(b[k]["ending_equity"]) for k in ORDER], [D(9999), D(10000), D(9998), D(9998)])
        self.assertEqual(rep["winners"], ["momentum1"])
        self.assertEqual(D(b["momentum1"]["vs_benchmark_dollars"]), D(1))

    def test_fee_one_dollar_flips_momentum_below_the_benchmark(self):
        rep = self.run_fee("1")
        b = board(rep)
        # M 10000 - 4 = 9996 ; B&H 9999 - 2 = 9997 ; S and B 9998 - 2 = 9996
        self.assertEqual([D(b[k]["ending_equity"]) for k in ORDER], [D(9997), D(9996), D(9996), D(9996)])
        self.assertEqual([(r["id"], r["rank"]) for r in rep["leaderboard"]],
                         [("buy_and_hold", 1), ("momentum1", 2), ("sma5", 2), ("breakout10", 2)])
        self.assertEqual(rep["winners"], [])
        self.assertEqual(rep["leaders"], ["buy_and_hold"])
        self.assertTrue(rep["winner_statement"].startswith("winner: none"))
        self.assertEqual(D(b["momentum1"]["vs_benchmark_dollars"]), D(-1))
        self.assertEqual(D(b["momentum1"]["vs_benchmark_pct_points"]), D("-0.01"))
        self.assertEqual((b["momentum1"]["fills"], D(b["momentum1"]["fees_paid"])), (4, D(4)))

    def test_fee_fifty_cents_is_an_exact_tie_and_a_tie_is_not_a_win(self):
        rep = self.run_fee("0.50")
        b = board(rep)
        # M 10000 - 2.00 = 9998 ; B&H 9999 - 1.00 = 9998 ; S and B 9998 - 1.00 = 9997
        self.assertEqual([D(b[k]["ending_equity"]) for k in ORDER], [D(9998), D(9998), D(9997), D(9997)])
        self.assertEqual([(r["id"], r["rank"]) for r in rep["leaderboard"]],
                         [("buy_and_hold", 1), ("momentum1", 1), ("sma5", 3), ("breakout10", 3)])
        self.assertEqual(b["momentum1"]["vs_benchmark"], "tie")
        self.assertEqual(rep["leaders"], ["buy_and_hold", "momentum1"])
        self.assertEqual(rep["winners"], [])

    def test_momentum_fill_audit_on_the_flip_tape(self):
        rep = self.run_fee("1")
        self.assertEqual(fills(rep, "momentum1"), [
            ("2e01", "open", "buy", 1, D(21), D(1), D(9978)),      # 10000 - 21 - 1
            ("2e02", "open", "sell", 1, D(19), D(1), D(9996)),     # 9978 + 19 - 1
            ("2e04", "open", "buy", 1, D(18), D(1), D(9977)),      # 9996 - 18 - 1  (bought at the LAST open)
            ("2e04", "close", "sell", 1, D(20), D(1), D(9996))])   # 9977 + 20 - 1  (liquidated the same day)


class AffordabilityAndRetries(unittest.TestCase):
    def test_buy_is_cut_to_what_cash_covers_including_the_fee(self):
        # cash 100, open 30: (100 - 1) / 30 = 3.3 -> 3 shares. 100 - 90 - 1 = 9. Sold 3 @ 31: 9 + 93 - 1 = 101.
        rep = report(tape([20] * 11, [(30, 31)]), cash="100")
        self.assertEqual(fills(rep, "buy_and_hold"), [
            ("2e01", "open", "buy", 3, D(30), D(1), D(9)),
            ("2e01", "close", "sell", 3, D(31), D(1), D(101))])

    def test_exact_cash_for_shares_but_not_for_the_fee_buys_one_fewer(self):
        # cash 300, open 30: 10 shares cost exactly 300, but the fee must fit too: (300-1)/30 -> 9 shares.
        rep = report(tape([20] * 11, [(30, 30)]), cash="300")
        self.assertEqual(fills(rep, "buy_and_hold")[0], ("2e01", "open", "buy", 9, D(30), D(1), D(29)))

    def test_zero_fill_costs_nothing_and_is_retried_while_still_long(self):
        # cash 30. e01 open 30: (30-1)/30 -> 0 shares, no fee. e02 open 30: again 0.
        # e03 open 29: (30-1)/29 -> 1 share, cash 0. Liquidated 1 @ 32: 0 + 32 - 1 = 31.
        rep = report(tape([20] * 11, [(30, 30), (30, 30), (29, 32)]), cash="30")
        self.assertEqual(fills(rep, "buy_and_hold"), [
            ("2e03", "open", "buy", 1, D(29), D(1), D(0)),
            ("2e03", "close", "sell", 1, D(32), D(1), D(31))])
        self.assertEqual([u["date"] for u in rep["entrants"]["buy_and_hold"]["unfilled_entries"]], ["2e01", "2e02"])
        self.assertEqual(D(board(rep)["buy_and_hold"]["fees_paid"]), D(2))
        self.assertEqual([D(p["equity"]) for p in rep["entrants"]["buy_and_hold"]["equity_at_closes"]],
                         [D(30), D(30), D(31)])

    def test_unfilled_entry_is_not_retried_once_the_target_is_flat(self):
        # cash 30. Warm-up ends 20 -> 31, so momentum is long for e01. e01 open 31: zero fill.
        # e01 close 30 < 31: flat. e02 open 10 is affordable but the target is flat: no buy.
        rep = report(tape([20] * 10 + [31], [(31, 30), (10, 30), (10, 30)]), cash="30")
        self.assertEqual(fills(rep, "momentum1"), [])
        self.assertEqual([u["date"] for u in rep["entrants"]["momentum1"]["unfilled_entries"]], ["2e01"])
        self.assertEqual(D(board(rep)["momentum1"]["ending_equity"]), D(30))

    def test_no_top_up_while_held(self):
        # cash 100, cap 10. e01 open 30 buys 3 (cash 9). e02 open 1: 9 more would be affordable and
        # the target is still long, but a held position is never topped up. Liquidated 3 @ 2: 9+6-1 = 14.
        rep = report(tape([20] * 11, [(30, 30), (1, 2)]), cash="100")
        self.assertEqual(fills(rep, "buy_and_hold"), [
            ("2e01", "open", "buy", 3, D(30), D(1), D(9)),
            ("2e02", "close", "sell", 3, D(2), D(1), D(14))])

    def test_cap_limits_shares_when_cash_is_plentiful(self):
        rep = report(tape([20] * 11, [(2, 2)]))
        self.assertEqual(fills(rep, "buy_and_hold")[0][3], 10)
        rep = report(tape([20] * 11, [(2, 2)]), cap=3)
        self.assertEqual(fills(rep, "buy_and_hold")[0][3], 3)

    def test_a_sale_that_cannot_pay_its_fee_stops_the_run(self):
        # cash 30 buys 1 @ 29 (cash 0); the last close 0.50 cannot cover the $1 fee. No report is made up.
        with self.assertRaises(EngineError):
            report(tape([20] * 11, [(29, "0.50")]), cash="30")


class FirstAndLastSessions(unittest.TestCase):
    def test_single_evaluation_session_buys_at_the_open_and_liquidates_at_the_close(self):
        # momentum long from warm-up (52 > 51). One session (52, 53): 10000-520-1 = 9479; +530-1 = 10008.
        rep = report(tape(WARM, [(52, 53)]))
        for eid in ("buy_and_hold", "momentum1"):
            self.assertEqual(fills(rep, eid), [
                ("2e01", "open", "buy", 10, D(52), D(1), D(9479)),
                ("2e01", "close", "sell", 10, D(53), D(1), D(10008))])
        self.assertEqual(fills(rep, "sma5"), [])
        self.assertEqual(rep["manifest"]["date_bounds"]["evaluation_sessions"], 1)
        self.assertEqual(rep["leaders"], ["buy_and_hold", "momentum1"])
        self.assertEqual(rep["winners"], [])

    def test_exit_at_the_last_open_leaves_nothing_to_liquidate(self):
        rep = report(tape(WARM, EVALS))
        self.assertEqual(fills(rep, "breakout10")[-1][:3], ("2e06", "open", "sell"))
        self.assertEqual(rep["entrants"]["breakout10"]["equity_at_closes"][-1]["held"], 0)

    def test_every_entrant_ends_flat_with_equity_equal_to_cash(self):
        for rows in (tape(WARM, EVALS), tape(FLIP_WARM, FLIP_EVALS), tape(WARM, [(52, 53)])):
            m = run_match(rows, "2e01")
            for e in m["entrants"]:
                self.assertEqual(e.account.held("ASSET"), 0)
                self.assertEqual(e.account.reserved, 0)
                self.assertEqual(e.ending_equity, e.account.equity({}))
                # cash identity: start - buys + sells - fees
                flow = sum((D(f["price"]) * f["qty"] * (1 if f["side"] == "sell" else -1) - D(f["fee"])
                            for f in e.fills), D(0))
                self.assertEqual(e.ending_equity, D(10000) + flow)


class InputChecks(unittest.TestCase):
    def test_warm_up_must_be_eleven_sessions(self):
        rows = tape(WARM, EVALS)
        with self.assertRaises(DataError) as cm:
            run_match(rows[1:], "2e01")                            # only 10 sessions before e01
        self.assertIn("need 11 sessions", str(cm.exception))
        run_match(rows, "2e01")                                    # exactly 11 is enough
        with self.assertRaises(DataError):
            run_match(rows, "1w05")

    def test_holdout_start_must_be_a_session_in_the_file(self):
        with self.assertRaises(DataError) as cm:
            run_match(tape(WARM, EVALS), "2e00")
        self.assertIn("next session in the file is 2e01", str(cm.exception))
        with self.assertRaises(DataError):
            run_match(tape(WARM, EVALS), "z99")

    def test_bad_parameters_and_unordered_rows_are_refused(self):
        rows = tape(WARM, EVALS)
        for kw in ({"cash": "0"}, {"cash": "-5"}, {"cap": 0}, {"cap": True}, {"fee": "-1"}):
            with self.assertRaises(ValueError):
                run_match(rows, "2e01", **kw)
        with self.assertRaises(TypeError):
            run_match(rows, "2e01", cash=10000.0)                  # floats never enter a ledger
        with self.assertRaises(DataError):
            run_match(rows[::-1], "2e01")
        with self.assertRaises(DataError):
            run_match(rows + [rows[-1]], "2e01")


class FixtureAndCli(unittest.TestCase):
    """fixtures/arena-synthetic.csv is the main tape above with calendar dates
    (2031-01-03 .. 2031-01-19) and two unused rows in front."""

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_fixture_report_matches_the_hand_worked_tape(self):
        rep = run_file(FIXTURE, "2031-01-14", engine_version=__version__)
        self.assertEqual(rep["schema"], SCHEMA)
        self.assertEqual([(r["id"], r["rank"], D(r["ending_equity"])) for r in rep["leaderboard"]],
                         [("momentum1", 1, D(10028)), ("buy_and_hold", 2, D(9988)), ("sma5", 2, D(9988)),
                          ("breakout10", 4, D(9918))])
        b = rep["manifest"]["date_bounds"]
        self.assertEqual((b["file_first_session"], b["warmup_first_session"], b["warmup_last_session"],
                          b["evaluation_first_session"], b["evaluation_last_session"]),
                         ("2031-01-01", "2031-01-03", "2031-01-13", "2031-01-14", "2031-01-19"))
        self.assertEqual((b["warmup_sessions"], b["evaluation_sessions"], b["sessions_before_warmup_not_used"]),
                         (11, 6, 2))
        self.assertEqual(rep["fill_audit"][0],
                         {"entrant": "buy_and_hold", "date": "2031-01-14", "session": "open", "side": "buy",
                          "qty": 10, "price": "52.00", "fee": "1", "cash_after": "9479.00", "held_after": 10,
                          "reason": "target long: buy up to cap"})

    def test_manifest_lets_the_run_be_reproduced(self):
        rep = run_file(FIXTURE, "2031-01-14", engine_version=__version__)
        m = rep["manifest"]
        with open(FIXTURE, "rb") as f:
            self.assertEqual(m["input"]["file_sha256"], hashlib.sha256(f.read()).hexdigest())
        self.assertEqual(m["input"]["file_name"], "arena-synthetic.csv")
        self.assertEqual(m["engine_version"], __version__)
        self.assertEqual(m["rules_version"], "arena-1")
        self.assertEqual(m["parameters"], {"initial_cash": "10000", "share_cap_per_trade": 10,
                                           "fee_per_filled_order": "1", "warmup_sessions": 11,
                                           "symbol_label": "ASSET", "holdout_start": "2031-01-14"})
        self.assertEqual([s["id"] for s in m["strategies"]], ORDER)
        self.assertTrue(all(s["definition"] for s in m["strategies"]))
        self.assertTrue(m["assumptions"])

    def test_cli_writes_identical_json_on_every_run(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.json"), os.path.join(d, "b.json")
            code, out, err = self.cli("arena", "--csv", FIXTURE, "--holdout-start", "2031-01-14", "--json", a)
            self.assertEqual((code, err), (0, ""))
            self.cli("arena", "--csv", FIXTURE, "--holdout-start", "2031-01-14", "--json", b)
            with open(a, "rb") as fa, open(b, "rb") as fb:
                raw = fa.read()
                self.assertEqual(raw, fb.read())
            self.assertNotIn(b"\r", raw)
            rep = json.loads(raw.decode("utf-8"))
            self.assertEqual(raw.decode("utf-8"), report_json(rep))   # stable under a load and re-dump
            self.assertEqual(rep["winners"], ["momentum1"])
            self.assertIn(hashlib.sha256(raw).hexdigest(), out)
        for needle in ("Leaderboard", "Fill audit", "winner: momentum1", "warm-up      2031-01-03 to 2031-01-13",
                       "evaluation   2031-01-14 to 2031-01-19", "momentum1     2031-01-17 open    sell", "2="):
            self.assertIn(needle, out)

    def test_same_rows_with_crlf_and_trailing_zero_changes_keep_the_used_rows_digest(self):
        with open(FIXTURE, "rb") as f:
            raw = f.read()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "crlf.csv")
            with open(p, "wb") as f:
                f.write(raw.replace(b"\n", b"\r\n").replace(b".00", b".0"))
            one = run_file(FIXTURE, "2031-01-14")
            two = run_file(p, "2031-01-14")
        self.assertNotEqual(one["manifest"]["input"]["file_sha256"], two["manifest"]["input"]["file_sha256"])
        self.assertEqual(one["manifest"]["used_rows_sha256"], two["manifest"]["used_rows_sha256"])
        self.assertEqual([D(r["ending_equity"]) for r in one["leaderboard"]],
                         [D(r["ending_equity"]) for r in two["leaderboard"]])

    def test_cli_parameters_and_failures(self):
        code, out, _ = self.cli("arena", "--csv", FIXTURE, "--holdout-start", "2031-01-14", "--fee", "0")
        self.assertEqual(code, 0)
        self.assertIn("fee 0 per filled order", out)
        for args in (("--holdout-start", "2031-01-05"),          # too little warm-up
                     ("--holdout-start", "2031-02-01"),          # not in the file
                     ("--holdout-start", "2031-01-14", "--cap", "0"),
                     ("--holdout-start", "2031-01-14", "--cash", "abc"),
                     ("--holdout-start", "2031-01-14", "--json", FIXTURE)):
            code, out, err = self.cli("arena", "--csv", FIXTURE, *args)
            self.assertEqual(code, 1, args)
            self.assertEqual(out, "")
            self.assertIn("No result was produced.", err)
        with open(FIXTURE, "rb") as f:
            self.assertTrue(f.read().startswith(b"Date,Open,Close"))   # the refused --json did not touch it

    def test_dirty_input_is_refused_by_the_shared_csv_checks(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "dirty.csv")
            with open(FIXTURE, "r", encoding="utf-8") as f:
                text = f.read()
            with open(p, "w", encoding="utf-8") as f:
                f.write(text.replace("2031-01-16,57.00,56.00", "2031-01-16,57.00,nan"))
            code, out, err = self.cli("arena", "--csv", p, "--holdout-start", "2031-01-14")
            self.assertEqual((code, out), (1, ""))
            self.assertIn("line", err)


class WhoBeatBuyAndHold(unittest.TestCase):
    """`beat_benchmark` answers "which candidates finished strictly above buy
    and hold", at any rank. `winners` stays the rank-1 subset."""

    # The fee flip tape with the last close changed from 20 to 10, cap 1 share. Targets are the
    # same as on the flip tape (the last close can never fill). Before fees:
    #   momentum1  -21 +19 -18 +10 = -10      (4 filled orders)
    #   buy_and_hold -21 +10       = -11      (2)
    #   sma5 and breakout10 -21 +19 = -2      (2 each)
    EVALS = [(21, 19), (19, 17), (17, 18), (18, 10)]

    def test_several_outperformers_at_different_ranks(self):
        rep = report(tape(FLIP_WARM, self.EVALS), cap=1, fee="0")
        b = board(rep)
        self.assertEqual([D(b[k]["ending_equity"]) for k in ORDER], [D(9989), D(9990), D(9998), D(9998)])
        self.assertEqual([(r["id"], r["rank"]) for r in rep["leaderboard"]],
                         [("sma5", 1), ("breakout10", 1), ("momentum1", 3), ("buy_and_hold", 4)])
        self.assertEqual(rep["winners"], ["sma5", "breakout10"])                  # rank 1 only
        self.assertEqual(rep["beat_benchmark"], ["sma5", "breakout10", "momentum1"])   # third place counts too
        self.assertEqual(rep["beat_benchmark_statement"],
                         "beat buy_and_hold: sma5 (+9), breakout10 (+9), momentum1 (+1)")

    def test_fee_removes_one_outperformer_but_not_the_others(self):
        # fee 1: momentum1 9990-4 = 9986 ; buy_and_hold 9989-2 = 9987 ; sma5 and breakout10 9998-2 = 9996
        rep = report(tape(FLIP_WARM, self.EVALS), cap=1, fee="1")
        b = board(rep)
        self.assertEqual([D(b[k]["ending_equity"]) for k in ORDER], [D(9987), D(9986), D(9996), D(9996)])
        self.assertEqual(rep["beat_benchmark"], ["sma5", "breakout10"])
        self.assertEqual(b["momentum1"]["vs_benchmark"], "below")

    def test_second_place_candidate_above_benchmark_is_listed_but_is_not_a_winner(self):
        # the main tape with fee 0:
        #  momentum1 10000-520+550 = 10030 ; buy_and_hold 10000-520+510 = 9990
        #  sma5 10000-540+530 = 9990 (tie) ; breakout10 10000-570+490 = 9920
        rep = report(tape(WARM, EVALS), fee="0")
        self.assertEqual(rep["winners"], ["momentum1"])
        self.assertEqual(rep["beat_benchmark"], ["momentum1"])                    # a tie is not above
        self.assertEqual(board(rep)["sma5"]["vs_benchmark"], "tie")

    def test_empty_list_and_explicit_none_when_nobody_beats_it(self):
        rep = report(tape(FLIP_WARM, FLIP_EVALS), cap=1, fee="1")
        self.assertEqual(rep["beat_benchmark"], [])
        self.assertEqual(rep["beat_benchmark_statement"], "beat buy_and_hold: none")
        tie = report(tape(FLIP_WARM, FLIP_EVALS), cap=1, fee="0.50")          # momentum1 ties the benchmark
        self.assertEqual(tie["beat_benchmark"], [])

    def test_all_three_tied_above(self):
        rep = report(tape([20] * 11, [(20, 20)] * 4))
        self.assertEqual(rep["beat_benchmark"], ["momentum1", "sma5", "breakout10"])
        self.assertEqual(rep["beat_benchmark"], rep["winners"])

    def test_text_and_json_both_carry_the_list(self):
        from paperarena.arena import render_text
        rep = report(tape(FLIP_WARM, self.EVALS), cap=1, fee="0")
        text = render_text(rep)
        self.assertIn("winners (tied): sma5, breakout10\n", text)
        self.assertIn("beat buy_and_hold: sma5 (+9), breakout10 (+9), momentum1 (+1)\n", text)
        self.assertEqual(json.loads(report_json(rep))["beat_benchmark"], ["sma5", "breakout10", "momentum1"])
        self.assertIn("beat buy_and_hold: none\n", render_text(report(tape(FLIP_WARM, FLIP_EVALS), cap=1)))


class OutputNeverReplacesTheInput(unittest.TestCase):
    """Reviewer's Windows repro: --csv Prices.csv --json pRices.csv replaced
    the input. Every alias below must exit 1, print nothing to stdout and
    leave the input bytes untouched."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.dir = self._dir.name
        self.csv = os.path.join(self.dir, "Prices.csv")
        with open(FIXTURE, "rb") as f:
            self.original = f.read()
        with open(self.csv, "wb") as f:
            f.write(self.original)

    def refused(self, json_path, csv_path=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["arena", "--csv", csv_path or self.csv, "--holdout-start", "2031-01-14",
                         "--json", json_path])
        self.assertEqual(code, 1, json_path)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("names the input file", err.getvalue())
        self.assertIn("No result was produced.", err.getvalue())
        with open(self.csv, "rb") as f:
            self.assertEqual(f.read(), self.original)

    def test_name_differing_only_in_letter_case(self):
        alias = os.path.join(self.dir, "pRices.csv")
        self.refused(alias)
        self.refused(os.path.join(self.dir, "PRICES.CSV"))
        # on a case-sensitive file system the alias would be a new file: it must not have been created
        self.assertEqual(sorted(os.listdir(self.dir)), ["Prices.csv"])

    def test_folder_name_differing_only_in_letter_case(self):
        sub = os.path.join(self.dir, "Data")
        os.mkdir(sub)
        inner = os.path.join(sub, "tape.csv")
        with open(inner, "wb") as f:
            f.write(self.original)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["arena", "--csv", inner, "--holdout-start", "2031-01-14",
                         "--json", os.path.join(self.dir, "DATA", "Tape.CSV")])
        self.assertEqual((code, out.getvalue()), (1, ""))
        with open(inner, "rb") as f:
            self.assertEqual(f.read(), self.original)

    def test_same_path_spelled_differently(self):
        self.refused(os.path.join(self.dir, ".", "Prices.csv"))
        self.refused(os.path.join(self.dir, "x", "..", "Prices.csv"))
        try:
            relative = os.path.relpath(self.csv)
        except ValueError:                 # Windows: temp folder on another drive than the current one
            relative = None
        if relative:
            self.refused(relative)

    def test_existing_hard_link_to_the_input(self):
        link = os.path.join(self.dir, "report.json")
        try:
            os.link(self.csv, link)
        except (OSError, NotImplementedError, AttributeError) as exc:
            self.skipTest("hard links not available here: %s" % exc)
        self.refused(link)
        with open(link, "rb") as f:
            self.assertEqual(f.read(), self.original)

    def test_existing_symbolic_link_to_the_input(self):
        link = os.path.join(self.dir, "report.json")
        try:
            os.symlink(self.csv, link)
        except (OSError, NotImplementedError, AttributeError) as exc:
            self.skipTest("symbolic links not available here (on Windows they need a privilege): %s" % exc)
        self.refused(link)
        self.assertTrue(os.path.islink(link))

    def test_input_given_through_a_link_and_output_as_the_real_file(self):
        link = os.path.join(self.dir, "alias.csv")
        try:
            os.symlink(self.csv, link)
        except (OSError, NotImplementedError, AttributeError) as exc:
            self.skipTest("symbolic links not available here: %s" % exc)
        self.refused(self.csv, csv_path=link)

    def test_same_file_helper(self):
        from paperarena.arena import same_file
        other = os.path.join(self.dir, "report.json")
        self.assertFalse(same_file(self.csv, other))                 # a new, different name
        self.assertTrue(same_file(self.csv, self.csv))
        self.assertTrue(same_file(self.csv, os.path.join(self.dir, "PRICES.csv")))
        with open(other, "w") as f:
            f.write("{}")
        self.assertFalse(same_file(self.csv, other))                 # an existing, different file

    def test_a_different_output_still_works_and_may_be_replaced_on_a_rerun(self):
        target = os.path.join(self.dir, "report.json")
        for _ in range(2):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["arena", "--csv", self.csv, "--holdout-start", "2031-01-14",
                                       "--json", target]), 0)
        with open(self.csv, "rb") as f:
            self.assertEqual(f.read(), self.original)
        with open(target, "rb") as f:
            self.assertEqual(json.loads(f.read().decode("utf-8"))["schema"], SCHEMA)

    def test_output_that_is_a_folder_is_refused(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["arena", "--csv", self.csv, "--holdout-start", "2031-01-14",
                                   "--json", self.dir]), 1)
        self.assertEqual(out.getvalue(), "")


class DigestIsOfTheBytesParsed(unittest.TestCase):
    def test_the_input_is_opened_exactly_once(self):
        import builtins
        from unittest import mock
        real_open, opened = builtins.open, []

        def counting(file, *a, **k):
            if isinstance(file, str) and os.path.abspath(file) == os.path.abspath(FIXTURE):
                opened.append(a[0] if a else k.get("mode", "r"))
            return real_open(file, *a, **k)

        with mock.patch("builtins.open", side_effect=counting):
            run_file(FIXTURE, "2031-01-14")
        self.assertEqual(opened, ["rb"])

    def test_rows_and_digest_come_from_the_same_bytes_even_if_the_file_changes(self):
        """Hand the engine bytes that differ from what is on disk. The digest
        and the simulated prices must both describe those bytes."""
        from unittest import mock
        with open(FIXTURE, "rb") as f:
            disk = f.read()
        # the same tape with the last close 51.00 -> 61.00: buy_and_hold then ends 9479+610-1 = 10088
        other = disk.replace(b"2031-01-19,49.00,51.00", b"2031-01-19,49.00,61.00")
        self.assertNotEqual(other, disk)
        sha = hashlib.sha256(other).hexdigest()
        with mock.patch("paperarena.arena.read_input", return_value=(other, sha)) as m:
            rep = run_file(FIXTURE, "2031-01-14")
        self.assertEqual(m.call_count, 1)
        self.assertEqual(rep["manifest"]["input"]["file_sha256"], sha)
        self.assertEqual(rep["manifest"]["input"]["file_bytes"], len(other))
        self.assertEqual(D(board(rep)["buy_and_hold"]["ending_equity"]), D(10088))
        self.assertEqual(rep["fill_audit"][1]["price"], "61.00")

    def test_read_input_hashes_what_it_returns(self):
        from paperarena.arena import read_input
        data, sha = read_input(FIXTURE)
        self.assertEqual(sha, hashlib.sha256(data).hexdigest())
        with open(FIXTURE, "rb") as f:
            self.assertEqual(data, f.read())

    def test_bom_and_crlf_bytes_parse_the_same_rows(self):
        with open(FIXTURE, "rb") as f:
            disk = f.read()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bom.csv")
            with open(p, "wb") as f:
                f.write(b"\xef\xbb\xbf" + disk.replace(b"\n", b"\r\n"))
            rep = run_file(p, "2031-01-14")
        self.assertEqual(rep["manifest"]["used_rows_sha256"],
                         run_file(FIXTURE, "2031-01-14")["manifest"]["used_rows_sha256"])

    def test_bytes_that_are_not_utf8_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bad.csv")
            with open(p, "wb") as f:
                f.write(b"Date,Open,Close\n2031-01-01,\xff\xfe,1\n")
            with self.assertRaises(DataError):
                run_file(p, "2031-01-14")


if __name__ == "__main__":
    unittest.main()

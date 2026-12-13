"""Regression cases for the execution engine and input validation."""
import contextlib
import io
import os
import tempfile
import unittest
from decimal import Decimal as Dec

from paperarena import Account, FeePolicy, EngineError
from paperarena.backtest import (Bar, DataError, load_open_close_csv, load_quote_tape_csv, load_rows_csv,
                                 run_buy_and_hold, run_close_momentum, run_sma_crossover)
from paperarena.cli import main
from paperarena.persist import CheckpointStore
from paperarena.stream import SequencedProcessor, rebuild, reconcile, validate_event


def fill(seq, order, exec_id, qty, price):
    return {"seq": seq, "type": "FILL", "order_id": order, "exec_id": exec_id, "qty": qty, "price": price}


def accept(seq, side, qty, limit=None, order_id="O1", symbol="X"):
    e = {"seq": seq, "type": "ORDER_ACCEPTED", "order_id": order_id, "symbol": symbol, "side": side, "qty": qty}
    if limit is not None:
        e["limit"] = limit
    return e


# ------------------------------------------------------------------ (1) stream
class FailedEventsLeaveNoTrace(unittest.TestCase):
    def test_unsupportable_order_accept_does_not_reserve(self):
        a = Account("25")
        p = SequencedProcessor(a, last_seq=0)
        self.assertEqual(p.receive(accept(1, "buy", 10, "10")), "quarantined")
        self.assertEqual((p.last_seq, a.cash, a.reserved, a.available), (0, Dec("25"), Dec("0"), Dec("25")))
        self.assertEqual((a.orders, a.open_orders()), ({}, []))
        self.assertTrue(p.needs_reconciliation)
        self.assertFalse(p.complete)

    def test_failed_fill_rolls_back_everything(self):
        a = Account("100", fee=FeePolicy("per_order", "1"))
        a.submit_limit_buy("X", 2, "10", order_id="O1")
        p = SequencedProcessor(a, last_seq=0)
        before = a.to_dict()
        self.assertEqual(p.receive(fill(1, "O1", "e1", 5, "10")), "quarantined")   # more than the order
        self.assertEqual(a.to_dict(), before)
        self.assertEqual(p.last_seq, 0)

    def test_unknown_side_never_defaults_to_buy(self):
        for side in ("BUY", "short", "", None, 1):
            a = Account("1000", positions={"X": 5})
            p = SequencedProcessor(a, last_seq=0)
            before = a.to_dict()
            self.assertEqual(p.receive(accept(1, side, 1, "10")), "quarantined", side)
            self.assertEqual(a.to_dict(), before)
            self.assertEqual((p.last_seq, p.buffer), (0, {}))

    def test_malformed_events_are_quarantined_without_touching_the_account(self):
        bad = [
            None, "FILL", {}, {"seq": 1}, {"seq": "1", "type": "HALT", "symbol": "X"},
            {"seq": True, "type": "SETTLE"}, {"seq": -1, "type": "SETTLE"},
            {"seq": 1, "type": "NOPE"},
            {"seq": 1, "type": "FILL", "order_id": "O1", "exec_id": "e", "qty": 1},              # no price
            fill(1, "O1", "e", 0, "10"), fill(1, "O1", "e", 1.5, "10"), fill(1, "O1", "e", True, "10"),
            fill(1, "O1", "e", 1, "-10"), fill(1, "O1", "e", 1, "NaN"), fill(1, "O1", "e", 1, "Infinity"),
            fill(1, "O1", "e", 1, 10.0), fill(1, "O1", "e", 1, "ten"), fill(1, "", "e", 1, "10"),
            accept(1, "buy", 1),                                                                 # buy with no limit
            accept(1, "sell", 1, "0"),
            {"seq": 1, "type": "QUOTE", "symbol": "X", "bids": [["10"]]},
            {"seq": 1, "type": "CORRECTION", "ref_exec_id": "e", "price": "0"},
        ]
        a = Account("100", positions={"X": 3})
        a.submit_sell("X", 3, order_id="O1")
        p = SequencedProcessor(a, last_seq=0)
        before = a.to_dict()
        for e in bad:
            self.assertEqual(p.receive(e), "quarantined", e)
            self.assertIsNotNone(validate_event(e))
        self.assertEqual(a.to_dict(), before)
        self.assertEqual((p.last_seq, p.buffer, len(p.quarantine)), (0, {}, len(bad)))
        # the gap at seq 1 is still open: a well-formed seq 1 applies afterwards
        self.assertEqual(p.receive(fill(1, "O1", "e", 1, "10")), "applied")
        self.assertEqual(a.cash, Dec("110"))

    def test_conflict_with_an_applied_event_stops_the_stream(self):
        a = Account("0", positions={"X": 3})
        a.submit_sell("X", 3, order_id="O1")
        p = SequencedProcessor(a, last_seq=0)
        p.receive(fill(1, "O1", "e1", 1, "10"))
        self.assertEqual(p.receive(fill(1, "O1", "e1", 1, "11")), "quarantined")
        self.assertTrue(p.needs_reconciliation)
        self.assertEqual(p.receive(fill(2, "O1", "e2", 1, "10")), "held")     # not applied on disputed history
        self.assertEqual((p.last_seq, a.cash, a.held("X")), (1, Dec("10"), 2))

    def test_conflict_with_a_buffered_event_stops_the_stream(self):
        a = Account("0", positions={"X": 3})
        a.submit_sell("X", 3, order_id="O1")
        p = SequencedProcessor(a, last_seq=0)
        self.assertEqual(p.receive(fill(2, "O1", "e2", 1, "10")), "buffered")
        self.assertEqual(p.receive(fill(2, "O1", "e2", 1, "12")), "quarantined")
        self.assertTrue(p.needs_reconciliation)
        self.assertEqual(p.receive(fill(1, "O1", "e1", 1, "10")), "held")
        self.assertEqual((p.last_seq, a.cash, a.held("X")), (0, Dec("0"), 3))


class ReconcileNeedsACompleteRebuild(unittest.TestCase):
    def good(self):
        a = Account("0", positions={"X": 3})
        a.submit_sell("X", 3, order_id="O1")
        return SequencedProcessor(a, last_seq=0).checkpoint()

    def test_missing_sequence_is_not_adoptable(self):
        r = reconcile({}, self.good(), [fill(2, "O1", "e2", 1, "10")])
        self.assertEqual((r["status"], r["adopt"]), ("unreconciled", None))
        self.assertIn("gap", r["reason"])
        self.assertFalse(rebuild(self.good(), [fill(2, "O1", "e2", 1, "10")]).complete)

    def test_quarantined_or_unappliable_log_is_not_adoptable(self):
        for log in ([fill(1, "O1", "e1", 9, "10")],                              # more than the order holds
                    [fill(1, "O1", "e1", 1, "10"), fill(1, "O1", "e1", 1, "11")],  # conflicting copies
                    [fill(1, "O1", "e1", 1, "10"), {"seq": 2, "type": "BOGUS"}]):
            r = reconcile({"settled": "10"}, self.good(), log)
            self.assertEqual((r["status"], r["adopt"]), ("unreconciled", None), log)

    def test_short_log_against_expected_cursor(self):
        log = [fill(1, "O1", "e1", 1, "10")]
        self.assertEqual(reconcile({"settled": "10"}, self.good(), log, expected_last_seq=2)["status"], "unreconciled")
        self.assertEqual(reconcile({"settled": "10"}, self.good(), log, expected_last_seq=1)["status"], "reconciled")

    def test_empty_observation_is_never_called_reconciled(self):
        r = reconcile({}, self.good(), [fill(1, "O1", "e1", 1, "10")])
        self.assertEqual(r["status"], "rebuilt_unverified")
        self.assertEqual(r["adopt"]["settled"], "10")


# -------------------------------------------------------------------- (2) cash
class ReservationsAreProtected(unittest.TestCase):
    def test_withdrawal_cannot_take_reserved_cash(self):
        a = Account("100")
        a.submit_limit_buy("X", 10, "10", order_id="O1")
        self.assertEqual(a.available, Dec("0"))
        with self.assertRaises(EngineError):
            a.deposit("-10")
        self.assertEqual((a.cash, a.available, a.external_flows), (Dec("100"), Dec("0"), []))
        a.ack_cancel("O1")
        a.deposit("-10")
        self.assertEqual((a.cash, a.available), (Dec("90"), Dec("90")))
        with self.assertRaises(EngineError):
            a.deposit("-90.01")

    def test_per_execution_fees_cannot_spend_another_orders_reservation(self):
        fee = FeePolicy("per_execution", "1")
        a = Account("97", fee=fee)
        o1 = a.submit_limit_buy("X", 4, "10", order_id="O1")
        self.assertEqual((o1.admitted, a.reserved), (4, Dec("44")))      # a fee is held for every share
        o2 = a.submit_limit_buy("Y", 5, "11", order_id="O2")
        self.assertEqual((o2.admitted, a.reserved, a.available), (4, Dec("92"), Dec("5")))   # clipped: 5 would need 60
        for _ in range(4):                                    # worst case: every share its own execution
            a.fill("O1", 1, "10")
            a.check_invariants()
            self.assertGreaterEqual(a.available, Dec("0"))
        for _ in range(4):
            a.fill("O2", 1, "11")
            a.check_invariants()
        self.assertEqual((a.held("X"), a.held("Y"), a.cash, a.fees_total), (4, 4, Dec("5"), Dec("8")))

    def test_buy_correction_cannot_take_reserved_cash(self):
        a = Account("100")
        a.submit_limit_buy("X", 1, "10", order_id="O1")
        ex = a.fill("O1", 1, "10")
        a.submit_limit_buy("Y", 9, "10", order_id="O2")       # reserves the remaining 90
        with self.assertRaises(EngineError):
            a.correct_fill(ex.id, "11")
        self.assertEqual((a.cash, a.available, ex.price), (Dec("90"), Dec("0"), Dec("10")))

    def test_sell_fee_larger_than_proceeds_cannot_drain_reservations(self):
        a = Account("10", fee=FeePolicy("per_order", "5"), positions={"X": 1})
        a.submit_limit_buy("Y", 1, "5", order_id="B", fee=FeePolicy())   # reserves 5
        o = a.submit_sell("X", 1)
        a.fill(o.id, 1, "1")                                  # net -4 fits in the unreserved 5
        self.assertEqual((a.cash, a.available), (Dec("6"), Dec("1")))
        a2 = Account("10", fee=FeePolicy("per_order", "50"), positions={"X": 1})
        o2 = a2.submit_sell("X", 1)
        with self.assertRaises(EngineError):
            a2.fill(o2.id, 1, "1")
        self.assertEqual((a2.cash, a2.held("X")), (Dec("10"), 1))


class DeferredSaleCorrection(unittest.TestCase):
    def sold(self):
        a = Account("0", settlement="deferred", positions={"X": 2})
        o = a.submit_sell("X", 1, order_id="S1")
        ex = a.fill("S1", 1, "10", exec_id="s-1")
        return a, ex

    def test_correction_before_settlement_stays_unsettled(self):
        a, ex = self.sold()
        self.assertEqual((a.settled, a.unsettled, a.available), (Dec("0"), Dec("10"), Dec("0")))
        self.assertEqual(a.correct_fill("s-1", "12"), Dec("2"))
        self.assertEqual((a.settled, a.unsettled, a.available), (Dec("0"), Dec("12"), Dec("0")))
        a.settle()
        self.assertEqual((a.settled, a.unsettled, a.available), (Dec("12"), Dec("0"), Dec("12")))

    def test_downward_correction_before_settlement(self):
        a, ex = self.sold()
        a.correct_fill("s-1", "9")
        self.assertEqual((a.settled, a.unsettled), (Dec("0"), Dec("9")))

    def test_correction_after_settlement_moves_settled_cash(self):
        a, ex = self.sold()
        a.settle()
        a.correct_fill("s-1", "12")
        self.assertEqual((a.settled, a.unsettled), (Dec("12"), Dec("0")))
        a.submit_limit_buy("Y", 1, "12", order_id="B1")       # reserves all 12
        with self.assertRaises(EngineError):
            a.correct_fill("s-1", "11")                       # clawback would hit reserved cash
        self.assertEqual((a.settled, a.available), (Dec("12"), Dec("0")))

    def test_correction_after_restart(self):
        with tempfile.TemporaryDirectory() as d:
            store = CheckpointStore(os.path.join(d, "c.json"))
            a = Account("0", settlement="deferred", positions={"X": 2})
            p = SequencedProcessor(a, last_seq=0, store=store)
            p.receive(accept(1, "sell", 1, order_id="S1"))
            p.receive(fill(2, "S1", "s-1", 1, "10"))
            del p, a

            p = SequencedProcessor.restart(store)             # unsettled flag must survive the restart
            p.receive({"seq": 3, "type": "CORRECTION", "ref_exec_id": "s-1", "price": "12"})
            a = p.account
            self.assertEqual((a.settled, a.unsettled, a.available), (Dec("0"), Dec("12"), Dec("0")))
            del p, a

            p = SequencedProcessor.restart(store)
            p.receive({"seq": 4, "type": "SETTLE"})
            p.receive({"seq": 5, "type": "CORRECTION", "ref_exec_id": "s-1", "price": "11"})
            a = p.account
            self.assertEqual((a.settled, a.unsettled, p.last_seq), (Dec("11"), Dec("0"), 5))


# ----------------------------------------------------------------- (3) replays
class ZeroFills(unittest.TestCase):
    DAYS = [("2020-01-02", {"S": Bar.prints("50", "51")}), ("2020-01-03", {"S": Bar.prints("52", "53")}),
            ("2020-01-06", {"S": Bar.prints("54", "55")})]

    def test_buy_and_hold_with_too_little_cash(self):
        r = run_buy_and_hold(self.DAYS, "S", 4, "30", FeePolicy("per_order", "0.10"))
        self.assertEqual((r.fills, r.final_cash, r.final_equity, r.fees, r.holdings),
                         ([], Dec("30"), Dec("30"), Dec("0"), {"S": 0}))
        self.assertEqual(r.signals[0]["outcome"].split(":")[0], "zero fill")

    def test_buy_and_hold_when_fee_is_the_shortfall(self):
        r = run_buy_and_hold(self.DAYS, "S", 1, "50", FeePolicy("per_order", "0.10"))
        self.assertEqual((r.fills, r.final_cash, r.fees), ([], Dec("50"), Dec("0")))

    def test_momentum_zero_fill_keeps_cash_and_logs_no_fill(self):
        r = run_close_momentum(self.DAYS, ["S"], "30", 4, FeePolicy("per_order", "0.10"), liquidate_at_final_close=True)
        self.assertEqual((r.fills, r.final_cash, r.fees), ([], Dec("30"), Dec("0")))

    def test_sma_logs_no_buy_when_no_share_fills(self):
        rows = [("2020-01-%02d" % d, "10", c) for d, c in
                ((1, "10"), (2, "10"), (3, "9"), (4, "12"), (5, "12"), (6, "8"), (7, "8"))]
        fee = FeePolicy("per_order", "0.10")
        rich = run_sma_crossover(rows, 2, "2020-01-03", fee, start_cash="100")
        self.assertEqual([(k, d) for k, d, _ in rich["fills"]], [("buy", "2020-01-05"), ("sell", "2020-01-07")])
        self.assertEqual(len(rich["trades"]), 1)
        poor = run_sma_crossover(rows, 2, "2020-01-03", fee, start_cash="5")
        self.assertEqual((poor["fills"], poor["trades"], poor["fees"], poor["net"]), ([], [], Dec("0"), Dec("0")))
        self.assertEqual(poor["account"].cash, Dec("5"))
        self.assertTrue(any(s["outcome"].startswith("zero fill") for s in poor["signals"]))
        self.assertTrue(any(s["outcome"] == "ignored: flat" for s in poor["signals"]))   # later sell while flat


# --------------------------------------------------------------- (4) CSV input
GOOD = "Date,Open,Close\n2034-12-19,40.25,42.25\n2034-12-20,42.50,43.25\n2034-12-21,43.00,43.50\n"


class TemporaryCsv(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def write(self, text, name="in.csv"):
        path = os.path.join(self.dir.name, name)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return path


class DirtyPriceInput(TemporaryCsv):
    def refused(self, text, loader=load_open_close_csv):
        with self.assertRaises(DataError):
            loader(self.write(text))

    def test_clean_file_loads(self):
        self.assertEqual(len(load_open_close_csv(self.write(GOOD))), 3)

    def test_identical_duplicate_is_collapsed(self):
        days = load_open_close_csv(self.write(GOOD + "2034-12-21,43.00,43.50\n"))
        self.assertEqual([d for d, _ in days], ["2034-12-19", "2034-12-20", "2034-12-21"])
        self.assertEqual(len(load_rows_csv(self.write(GOOD.replace("\n2034-12-20", "\n2034-12-19,40.25,42.25\n2034-12-20")))), 3)

    def test_conflicting_duplicate_is_refused(self):
        self.refused(GOOD + "2034-12-21,43.00,44.25\n")
        self.refused(GOOD + "2034-12-21,43.00,44.25\n", loader=load_rows_csv)

    def test_nonchronological_sessions_are_refused(self):
        self.refused("Date,Open,Close\n2034-12-20,42.50,43.25\n2034-12-19,40.25,42.25\n")

    def test_bad_prices_are_refused(self):
        for bad in ("0.00", "-1", "NaN", "Infinity", "-Infinity", "abc", "", "1e999999999"):
            self.refused(GOOD + "2034-12-22,%s,41.00\n" % bad)
            self.refused(GOOD + "2034-12-22,41.25,%s\n" % bad)
        self.refused("Date,Open,Close\n2034-12-26,0.00,0.00\n")

    def test_empty_and_malformed_files_are_refused(self):
        self.refused("")
        self.refused("Date,Open,Close\n")
        self.refused("Date,Open\n2034-12-19,40.25\n")
        self.refused(GOOD + "2034-12-22,41.25\n")
        self.refused(GOOD + "22/12/2034,41.25,41.00\n")
        self.refused(GOOD + "20341222,41.25,41.00\n")

    def test_conflicting_rows_with_duplicates_are_refused(self):
        staged = ("Date,Open,Close\n2034-12-19,40.25,42.25\n2034-12-20,42.50,43.25\n2034-12-20,42.50,43.25\n"
                  "2034-12-21,43.00,43.50\n2034-12-22,41.25,41.00\n2034-12-22,41.25,41.50\n"
                  "2034-12-23,40.00,40.50\n2034-12-26,0.00,0.00\n2034-12-27,42.00,44.00\n")
        with self.assertRaises(DataError) as cm:
            load_open_close_csv(self.write(staged))
        self.assertIn("2034-12-22", str(cm.exception))        # the Dec 20 duplicate passed; Dec 22 conflict stops it

    def test_cli_refuses_dirty_input_with_no_result(self):
        path = self.write(GOOD + "2034-12-21,43.00,44.25\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["backtest", "--csv", path, "--qty", "4", "--fee", "0.10"])
        self.assertEqual(code, 1)
        self.assertIn("conflicting rows for 2034-12-21", err.getvalue())
        self.assertNotIn("final equity", out.getvalue())

    def test_cli_missing_file_and_bad_arguments(self):
        for argv in (["backtest", "--csv", os.path.join(self.dir.name, "nope.csv"), "--qty", "4"],
                     ["backtest", "--csv", self.write(GOOD), "--qty", "0"],
                     ["backtest", "--csv", self.write(GOOD), "--qty", "4", "--fee", "abc"],
                     ["backtest", "--csv", self.write(GOOD), "--qty", "4", "--cash", "NaN"],
                     ["drawdown", "500", "x"]):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(argv)
            self.assertEqual(code, 1, argv)
            self.assertIn("error:", err.getvalue())
            self.assertNotIn("final equity", out.getvalue())


TAPE = "Day,Symbol,OpenBid,OpenAsk,Close,CloseBid\nD1,A,69.70,69.80,70,69.95\nD1,B,49.80,49.90,50,49.95\nD2,A,70.40,70.50,71,70.95\nD2,B,50.10,50.20,51,50.95\n"


class DirtyQuoteTape(TemporaryCsv):
    def refused(self, text, loader=load_quote_tape_csv):
        with self.assertRaises(DataError):
            loader(self.write(text))

    def test_clean_file_loads(self):
        self.assertEqual(len(load_quote_tape_csv(self.write(TAPE))), 2)

    def test_identical_duplicate_is_collapsed(self):
        days = load_quote_tape_csv(self.write(TAPE + "D2,B,50.10,50.20,51,50.95\n"))
        self.assertEqual([(d, sorted(b)) for d, b in days], [("D1", ["A", "B"]), ("D2", ["A", "B"])])

    def test_conflicting_duplicate_is_refused(self):
        self.refused(TAPE + "D2,B,50.10,50.20,51,50.90\n")    # must not silently overwrite
        self.refused(TAPE.replace("D1,B,49.80", "D1,A,69.70,69.80,70,69.90\nD1,B,49.80"))

    def test_nonchronological_sessions_are_refused(self):
        self.refused(TAPE + "D1,A,69.70,69.80,70,69.95\nD3,A,1,2,3,4\nD3,B,1,2,3,4\nD1,C,1,2,3,4\n")
        self.refused(TAPE + "D3,A,1,2,3,4\nD3,B,1,2,3,4\nD2,C,1,2,3,4\n")

    def test_bad_prices_are_refused(self):
        for bad in ("0", "-1", "NaN", "Infinity", "abc", ""):
            for col in range(4):
                vals = ["71.90", "72.00", "70", "69.95"]
                vals[col] = bad
                self.refused(TAPE + "D3,A,%s\n" % ",".join(vals))
        self.refused(TAPE + "D3,A,72.10,72.00,70,69.95\nD3,B,59.80,60.00,60,59.95\n")   # bid above ask

    def test_empty_and_malformed_files_are_refused(self):
        self.refused("")
        self.refused("Day,Symbol,OpenBid,OpenAsk,Close,CloseBid\n")
        self.refused(TAPE + "D3,A,71.90,72.00,70,69.95\n")    # day 3 is missing symbol B

if __name__ == "__main__":
    unittest.main()

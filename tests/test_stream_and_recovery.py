"""Event integrity, restarts, halts and torn state."""
import json
import os
import tempfile
import unittest
from decimal import Decimal as Dec

from paperarena import Account, FeePolicy
from paperarena.persist import CheckpointStore, TornCheckpointError
from paperarena.stream import SequencedProcessor, rebuild, reconcile


def fill(seq, order, exec_id, qty, price):
    return {"seq": seq, "type": "FILL", "order_id": order, "exec_id": exec_id, "qty": qty, "price": price}


class EventIntegrity(unittest.TestCase):
    """$200, buy 6 R at a $20 limit, $1 fee once; last applied seq 70."""

    def setUp(self):
        self.a = Account("200", fee=FeePolicy("per_order", "1"))
        self.a.submit_limit_buy("R", 6, "20", order_id="R1")
        self.p = SequencedProcessor(self.a, last_seq=70)

    def row(self):
        a = self.a
        return (str(a.cash), str(a.reserved), str(a.available), a.held("R"))

    def test_out_of_order_duplicate_cancel_and_correction(self):
        p = self.p
        b = fill(72, "R1", "b", 2, "19.75")
        self.assertEqual(self.row(), ("200", "121", "79", 0))
        self.assertEqual(p.receive(b), "buffered")                 # gap at 71
        self.assertEqual(self.row(), ("200", "121", "79", 0))
        self.assertEqual(p.receive(fill(71, "R1", "a", 3, "19.90")), "applied")
        self.assertEqual(p.applied_log, [71, 72])                  # 71 first, then buffered 72
        self.assertEqual(self.row(), ("99.80", "20", "79.80", 5))
        self.assertEqual(p.receive(dict(b)), "duplicate")
        self.assertEqual(self.row(), ("99.80", "20", "79.80", 5))
        self.assertEqual(p.receive({"seq": 73, "type": "CANCEL_ACK", "order_id": "R1"}), "applied")
        self.assertEqual(self.row(), ("99.80", "0", "99.80", 5))
        self.assertEqual(p.receive({"seq": 74, "type": "CORRECTION", "ref_exec_id": "a", "price": "19.80"}), "applied")
        self.assertEqual(self.row(), ("100.10", "0", "100.10", 5))
        self.assertEqual(self.a.fees_total, Dec("1"))              # correction charges no new fee

    def test_state_after_seq_71_alone(self):
        self.p.receive(fill(71, "R1", "a", 3, "19.90"))
        self.assertEqual(self.row(), ("139.30", "60", "79.30", 3))

    def test_conflicting_content_is_quarantined_not_applied(self):
        p = self.p
        p.receive(fill(71, "R1", "a", 3, "19.90"))
        self.assertEqual(p.receive(fill(71, "R1", "a", 3, "19.00")), "quarantined")
        self.assertEqual(self.row(), ("139.30", "60", "79.30", 3))
        self.assertEqual(len(p.quarantine), 1)
        self.assertTrue(p.needs_reconciliation)                    # disputed history: stream stops
        self.assertEqual(p.receive(fill(72, "R1", "b", 2, "19.75")), "held")
        self.assertEqual(self.row(), ("139.30", "60", "79.30", 3))

    def test_execution_id_reused_with_different_content_stops_the_stream(self):
        p = self.p
        p.receive(fill(71, "R1", "a", 3, "19.90"))
        self.assertEqual(p.receive(fill(72, "R1", "a", 1, "19.00")), "quarantined")
        self.assertTrue(p.needs_reconciliation)
        self.assertEqual((p.last_seq, self.row()), (71, ("139.30", "60", "79.30", 3)))

    def test_same_execution_under_new_seq_is_not_posted_twice(self):
        p = self.p
        p.receive(fill(71, "R1", "a", 3, "19.90"))
        self.assertEqual(p.receive(fill(72, "R1", "a", 3, "19.90")), "applied")   # consumed as a no-op
        self.assertEqual(self.row(), ("139.30", "60", "79.30", 3))


M_STREAM = [
    {"seq": 211, "type": "ORDER_ACCEPTED", "order_id": "M1", "symbol": "M", "side": "sell", "qty": 4},
    fill(212, "M1", "m-212", 2, "30"),
    fill(212, "M1", "m-212", 2, "30"),                  # duplicate replay
    {"seq": 213, "type": "HALT", "symbol": "M"},
    {"seq": 214, "type": "CANCEL_ACK", "order_id": "M1"},
    {"seq": 215, "type": "RESUME", "symbol": "M"},
]


def m_checkpoint():
    a = Account("500", fee=FeePolicy("per_order", "1"), positions={"M": 4})
    return SequencedProcessor(a, last_seq=210)


class RestartAndHalt(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "checkpoint.json")

    def tearDown(self):
        self.dir.cleanup()

    def test_crash_before_durable_write_then_replay(self):
        store = CheckpointStore(self.path)
        store.save(m_checkpoint().checkpoint())                    # atomic checkpoint after seq 210

        doomed = SequencedProcessor.restart(store)
        doomed.store = None                                        # processed in memory only, then "crash"
        doomed.receive(M_STREAM[0])
        doomed.receive(M_STREAM[1])
        self.assertEqual(doomed.account.cash, Dec("559"))
        del doomed

        p = SequencedProcessor.restart(store)                      # durable state is still seq 210
        self.assertEqual((p.last_seq, p.account.cash, p.account.held("M")), (210, Dec("500"), 4))
        states = []
        for e in M_STREAM:
            p.receive(e)
            a = p.account
            states.append((p.last_seq, str(a.cash), a.held("M"), a.open_quantity("M"), str(a.fees_total),
                           "M" in a.halted))
        self.assertEqual(states, [
            (211, "500", 4, 4, "0", False),
            (212, "559", 2, 2, "1", False),
            (212, "559", 2, 2, "1", False),      # duplicate: no second sale, no second fee
            (213, "559", 2, 2, "1", True),       # halt
            (214, "559", 2, 0, "1", True),       # cancel BEFORE resume
            (215, "559", 2, 0, "1", False),      # resume with no open order
        ])
        # a fresh bid after resume has no order to trade against
        self.assertEqual(p.account.open_orders("M"), [])
        self.assertEqual(SequencedProcessor.restart(store).view(), p.view())

    def test_crash_at_every_point_converges_to_the_same_state(self):
        clean = m_checkpoint()
        clean.receive_all(M_STREAM)
        want = clean.view()
        for crash_after in range(len(M_STREAM) + 1):
            store = CheckpointStore(self.path)
            store.save(m_checkpoint().checkpoint())
            first = SequencedProcessor.restart(store)
            first.receive_all(M_STREAM[:crash_after])              # each applied event was checkpointed
            del first
            second = SequencedProcessor.restart(store)
            second.receive_all(M_STREAM)                           # authority replays everything
            self.assertEqual(second.view(), want, "crash after %d events" % crash_after)

    def test_out_of_order_halt_resume_quote_cancel(self):
        a = Account("50", fee=FeePolicy("per_order", "0.40"), positions={"X": 3})
        a.submit_sell("X", 3, order_id="X1")
        p = SequencedProcessor(a, last_seq=30)
        p.receive(fill(31, "X1", "x-31", 1, "10"))
        self.assertEqual((a.cash, a.held("X"), a.open_quantity("X")), (Dec("59.60"), 2, 2))
        self.assertEqual(p.receive({"seq": 33, "type": "RESUME", "symbol": "X"}), "buffered")
        self.assertEqual(p.receive({"seq": 32, "type": "HALT", "symbol": "X"}), "applied")
        self.assertEqual(p.receive({"seq": 35, "type": "QUOTE", "symbol": "X", "bids": [["9.50", 2]]}), "buffered")
        self.assertEqual(p.receive({"seq": 34, "type": "CANCEL_ACK", "order_id": "X1"}), "applied")
        self.assertEqual(p.applied_log, [31, 32, 33, 34, 35])
        self.assertEqual((a.cash, a.held("X"), a.open_quantity("X"), a.fees_total),
                         (Dec("59.60"), 2, 0, Dec("0.40")))
        self.assertNotIn("X", a.halted)
        self.assertEqual(len(a.executions), 1)                     # the seq-35 quote filled nothing

    def test_torn_checkpoint_is_refused(self):
        store = CheckpointStore(self.path)
        p = m_checkpoint()
        p.store = store
        p.receive_all(M_STREAM[:2])                                # durable: cash 559, cursor 212
        with open(self.path) as f:
            payload = json.load(f)
        payload["state"]["last_seq"] = 210                         # balances persisted, cursor did not
        with open(self.path, "w") as f:
            json.dump(payload, f)
        with self.assertRaises(TornCheckpointError):
            SequencedProcessor.restart(store)

    def test_torn_state_reconciliation(self):
        a = Account("50", fee=FeePolicy("per_order", "0.40"), positions={"X": 3})
        a.submit_sell("X", 3, order_id="X1")
        good = SequencedProcessor(a, last_seq=30).checkpoint()     # known-good snapshot at seq 30
        log = [fill(31, "X1", "x-31", 1, "10")]
        observed = {"settled": "59.60", "positions": {"X": 2}, "last_seq": 30}   # fee flag, journal unknown

        r = reconcile(observed, good, log)
        self.assertEqual(r["status"], "mismatch")
        self.assertEqual(r["differences"], {"last_seq": {"observed": 30, "rebuilt": 31}})
        self.assertIn("fees_total", r["not_visible_in_observed"])
        self.assertEqual(r["adopt"]["settled"], "59.60")
        self.assertEqual(r["adopt"]["fees_total"], "0.40")

        # without a good checkpoint and log nothing can be proven
        self.assertEqual(reconcile(observed, None)["status"], "unreconciled")

        # the outcomes a naive replay onto the torn balances could produce
        for fee_flag_survived, expect in ((True, "69.60"), (False, "69.20")):
            n = Account("59.60", fee=FeePolicy("per_order", "0.40"), positions={"X": 2})
            o = n.submit_sell("X", 2, order_id="X1")
            o.fee_charged = fee_flag_survived
            SequencedProcessor(n, last_seq=30).receive(log[0])
            self.assertEqual((str(n.cash), n.held("X")), (expect, 1))
        # a surviving journal makes the replay a no-op instead
        j = rebuild(good, log)
        self.assertEqual(j.receive(dict(log[0])), "duplicate")
        self.assertEqual(j.account.cash, Dec("59.60"))


if __name__ == "__main__":
    unittest.main()

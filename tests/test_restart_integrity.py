"""Recovery invariants checked against real checkpoints in temporary directories."""
import os
from decimal import Decimal
import tempfile
import unittest
from unittest import mock

from paperarena.core import Account
from paperarena.persist import CheckpointStore, CheckpointWriteError
from paperarena.stream import ReconciliationError, SequencedProcessor, validate_event

ACCEPT_1 = {"seq": 1, "type": "ORDER_ACCEPTED", "order_id": "o1", "symbol": "X",
            "side": "buy", "qty": 1, "limit": "10"}
ACCEPT_1_CONFLICT = dict(ACCEPT_1, qty=2)
FILL_2 = {"seq": 2, "type": "FILL", "order_id": "o1", "exec_id": "e1", "qty": 1, "price": "10"}
FILL_2_CONFLICT = dict(FILL_2, price="9")


class DiskCase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = os.path.join(self._dir.name, "checkpoint.json")
        self.store = CheckpointStore(self.path)

    def fresh(self):
        return SequencedProcessor(Account("100"), 0, self.store)


class StopSurvivesRestart(DiskCase):
    def test_conflict_with_applied_event_stays_stopped_after_restart(self):
        p = self.fresh()
        self.assertEqual(p.receive(ACCEPT_1), "applied")
        self.assertEqual(p.receive(ACCEPT_1_CONFLICT), "quarantined")
        self.assertTrue(p.needs_reconciliation)

        r = SequencedProcessor.restart(CheckpointStore(self.path))   # a new process
        self.assertTrue(r.needs_reconciliation)
        self.assertFalse(r.complete)
        self.assertEqual(r.last_seq, 1)
        # diagnostics: what arrived, why it was refused, and what it disagreed with
        self.assertEqual(r.stop["seq"], 1)
        self.assertIn("conflicts with the applied event", r.stop["reason"])
        self.assertEqual(len(r.quarantine), 1)
        self.assertEqual(r.quarantine[0]["event"], ACCEPT_1_CONFLICT)
        self.assertIn('"qty":1', r.quarantine[0]["conflicts_with"])

        before = r.account.to_dict()
        self.assertEqual(r.receive(FILL_2), "held")
        self.assertEqual(r.last_seq, 1)
        self.assertEqual(r.account.to_dict(), before)
        self.assertEqual(r.account.positions.get("X", 0), 0)

        # and it is still stopped, with the held fill, after a second restart
        r2 = SequencedProcessor.restart(CheckpointStore(self.path))
        self.assertTrue(r2.needs_reconciliation)
        self.assertEqual(r2.buffer, {2: FILL_2})
        self.assertEqual(r2.receive(FILL_2), "duplicate")
        self.assertEqual(r2.last_seq, 1)

    def test_buffered_conflict_stays_stopped_after_restart(self):
        p = self.fresh()
        self.assertEqual(p.receive(FILL_2), "buffered")          # seq 1 not here yet
        self.assertEqual(p.receive(FILL_2_CONFLICT), "quarantined")
        self.assertTrue(p.needs_reconciliation)

        r = SequencedProcessor.restart(CheckpointStore(self.path))
        self.assertTrue(r.needs_reconciliation)
        self.assertEqual(r.last_seq, 0)
        self.assertEqual(r.buffer, {2: FILL_2})
        self.assertEqual(r.quarantine[0]["event"], FILL_2_CONFLICT)
        self.assertIn("conflicts with a buffered event", r.quarantine[0]["reason"])
        self.assertIn('"price":"10"', r.quarantine[0]["conflicts_with"])
        # the gap filler arrives after the restart: nothing may apply
        self.assertEqual(r.receive(ACCEPT_1), "held")
        self.assertEqual(r.last_seq, 0)
        self.assertEqual(r.account.cash, Decimal("100"))
        self.assertEqual(r.account.reserved, 0)

    def test_unappliable_event_stop_survives_restart(self):
        p = SequencedProcessor(Account("5"), 0, self.store)     # cannot support a $10 buy
        self.assertEqual(p.receive(ACCEPT_1), "quarantined")
        r = SequencedProcessor.restart(CheckpointStore(self.path))
        self.assertTrue(r.needs_reconciliation)
        self.assertIn("could not be applied", r.stop["reason"])
        self.assertEqual(r.receive(dict(FILL_2, seq=1)), "held")

    def test_plain_buffer_and_malformed_quarantine_survive_without_a_stop(self):
        p = self.fresh()
        self.assertEqual(p.receive(FILL_2), "buffered")
        self.assertEqual(p.receive({"seq": 3, "type": "NOPE"}), "quarantined")
        r = SequencedProcessor.restart(CheckpointStore(self.path))
        self.assertFalse(r.needs_reconciliation)
        self.assertEqual(len(r.quarantine), 1)
        self.assertEqual(r.receive(ACCEPT_1), "applied")        # drains seq 1 then the saved seq 2
        self.assertEqual(r.last_seq, 2)
        self.assertEqual(r.account.positions["X"], 1)
        self.assertEqual(r.account.cash, Decimal("90"))

    def test_old_checkpoint_without_integrity_block_loads_as_running(self):
        p = self.fresh()
        p.receive(ACCEPT_1)
        state = p.checkpoint()
        del state["integrity"]
        self.store.save(state)
        r = SequencedProcessor.restart(self.store)
        self.assertFalse(r.needs_reconciliation)
        self.assertEqual(r.receive(FILL_2), "applied")


class OnlyACleanRebuildClearsTheStop(DiskCase):
    def stopped(self):
        genesis = self.fresh().checkpoint()
        p = self.fresh()
        p.receive(ACCEPT_1)
        p.receive(ACCEPT_1_CONFLICT)
        return genesis

    def test_clean_complete_rebuild_resumes_and_is_durable(self):
        genesis = self.stopped()
        p = SequencedProcessor.resume_reconciled(self.store, genesis, [ACCEPT_1, FILL_2], expected_last_seq=2)
        self.assertTrue(p.complete)
        r = SequencedProcessor.restart(CheckpointStore(self.path))
        self.assertFalse(r.needs_reconciliation)
        self.assertEqual(r.quarantine, [])
        self.assertEqual(r.last_seq, 2)
        self.assertEqual(r.account.positions["X"], 1)
        self.assertEqual(r.account.cash, Decimal("90"))

    def test_refused_rebuilds_leave_the_stop_on_disk(self):
        genesis = self.stopped()
        stopped_state = self.store.load()
        bad = [
            (genesis, [FILL_2], 2),                               # gap at seq 1
            (genesis, [ACCEPT_1, ACCEPT_1_CONFLICT], 1),          # log itself conflicts
            (genesis, [ACCEPT_1], 2),                             # log too short
            (stopped_state, [FILL_2], 2),                         # "good" checkpoint is the stopped one
        ]
        for good, log, upto in bad:
            with self.assertRaises(ReconciliationError):
                SequencedProcessor.resume_reconciled(self.store, good, log, expected_last_seq=upto)
            self.assertTrue(SequencedProcessor.restart(self.store).needs_reconciliation)
        self.assertEqual(self.store.load(), stopped_state)


class FailedWriteIsNotAnAcknowledgement(DiskCase):
    def failing(self):
        return mock.patch("paperarena.persist.os.replace", side_effect=OSError("disk full"))

    def test_failed_write_on_apply_raises_and_nothing_advances(self):
        p = self.fresh()
        self.assertEqual(p.receive(ACCEPT_1), "applied")
        on_disk = self.store.load()
        before = p.account.to_dict()
        with self.failing():
            with self.assertRaises(CheckpointWriteError):
                p.receive(FILL_2)
            self.assertEqual(p.last_seq, 1)
            self.assertNotIn("2", p.journal)
            self.assertEqual(p.applied_log, [1])
            self.assertEqual(p.account.to_dict(), before)
            self.assertTrue(p.unsaved)
            with self.assertRaises(CheckpointWriteError):        # a retry is not acknowledged either
                p.receive(FILL_2)
            self.assertEqual(p.last_seq, 1)
        self.assertEqual(self.store.load(), on_disk)             # old checkpoint intact
        self.assertFalse(os.path.exists(self.path + ".tmp"))
        self.assertEqual(SequencedProcessor.restart(self.store).last_seq, 1)
        # the disk works again: the retry is applied and durable
        self.assertEqual(p.receive(FILL_2), "applied")
        self.assertFalse(p.unsaved)
        r = SequencedProcessor.restart(CheckpointStore(self.path))
        self.assertEqual(r.last_seq, 2)
        self.assertEqual(r.account.to_dict(), p.account.to_dict())

    def test_first_ever_write_fails_leaves_no_checkpoint(self):
        p = self.fresh()
        with self.failing():
            with self.assertRaises(CheckpointWriteError):
                p.receive(ACCEPT_1)
        self.assertEqual(p.last_seq, 0)
        self.assertEqual(p.account.reserved, 0)
        self.assertFalse(self.store.exists())
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_failed_write_of_a_stop_raises_and_the_stop_is_saved_later(self):
        p = self.fresh()
        p.receive(ACCEPT_1)
        with self.failing():
            with self.assertRaises(CheckpointWriteError):
                p.receive(ACCEPT_1_CONFLICT)
        self.assertTrue(p.needs_reconciliation)                  # memory stays on the safe side
        self.assertTrue(p.unsaved)
        self.assertFalse(SequencedProcessor.restart(self.store).needs_reconciliation)  # disk never got it
        self.assertEqual(p.receive(FILL_2), "held")              # next successful write carries the stop
        r = SequencedProcessor.restart(CheckpointStore(self.path))
        self.assertTrue(r.needs_reconciliation)
        self.assertEqual(r.quarantine[0]["event"], ACCEPT_1_CONFLICT)

    def test_failed_write_in_the_middle_of_a_drain(self):
        p = self.fresh()
        self.assertEqual(p.receive(FILL_2), "buffered")
        real = os.replace
        calls = []

        def second_fails(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("disk full")
            return real(src, dst)

        with mock.patch("paperarena.persist.os.replace", side_effect=second_fails):
            with self.assertRaises(CheckpointWriteError):
                p.receive(ACCEPT_1)                              # seq 1 saved, seq 2 not
        self.assertEqual(p.last_seq, 1)
        self.assertEqual(p.account.positions.get("X", 0), 0)
        r = SequencedProcessor.restart(CheckpointStore(self.path))
        self.assertEqual(r.last_seq, 1)
        self.assertEqual(r.account.to_dict(), p.account.to_dict())

    def test_store_save_reports_failure_and_keeps_old_file(self):
        self.store.save({"a": 1})
        with self.failing():
            with self.assertRaises(CheckpointWriteError):
                self.store.save({"a": 2})
        with self.assertRaises(CheckpointWriteError):
            self.store.save({"a": {1, 2}})                       # not serialisable
        self.assertEqual(self.store.load(), {"a": 1})


class QuoteShape(DiskCase):
    BAD = [
        {"bids": None}, {"bids": 5}, {"bids": "10"}, {"bids": {"10": 1}}, {"bids": True},
        {"asks": None}, {"asks": 7}, {"bids": [["10", 1]], "asks": None},
        {"bids": [5]}, {"bids": [["10"]]}, {"bids": [["10", -1]]}, {"bids": [["x", 1]]},
        {"bids": [[10.5, 1]]}, {"bids": [["10", 1.0]]}, {"bids": [None]},
    ]

    def test_bad_quote_shapes_are_quarantined_not_raised(self):
        for extra in self.BAD:
            with self.subTest(extra=extra):
                event = dict({"seq": 1, "type": "QUOTE", "symbol": "X"}, **extra)
                self.assertIsNotNone(validate_event(event))
                p = SequencedProcessor(Account("100"), 0, self.store)
                before = p.account.to_dict()
                self.assertEqual(p.receive(event), "quarantined")
                self.assertEqual(p.last_seq, 0)
                self.assertEqual(p.quotes, {})
                self.assertEqual(p.account.to_dict(), before)
                self.assertFalse(p.needs_reconciliation)         # malformed: seq 1 stays a gap
                r = SequencedProcessor.restart(CheckpointStore(self.path))
                self.assertEqual(len(r.quarantine), 1)
                self.assertIn("malformed", r.quarantine[0]["reason"])

    def test_good_quote_shapes_still_apply(self):
        for extra in ({}, {"bids": []}, {"bids": [["10", 3]], "asks": [["10.05", 0]]}):
            with self.subTest(extra=extra):
                p = SequencedProcessor(Account("100"), 0)
                event = dict({"seq": 1, "type": "QUOTE", "symbol": "X"}, **extra)
                self.assertEqual(p.receive(event), "applied")
                self.assertEqual(p.account.positions.get("X", 0), 0)

    def test_event_that_cannot_be_serialised_is_quarantined(self):
        p = self.fresh()
        event = {"seq": 1, "type": "QUOTE", "symbol": "X", "bids": [], "note": {1, 2}}
        self.assertEqual(p.receive(event), "quarantined")
        self.assertEqual(p.last_seq, 0)
        r = SequencedProcessor.restart(CheckpointStore(self.path))
        self.assertIn("unserialisable_repr", r.quarantine[0]["event"])


if __name__ == "__main__":
    unittest.main()

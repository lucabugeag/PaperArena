"""Authoritative, sequenced event stream.

Rules:
* Events apply in sequence-number order only. A gap is buffered, never skipped.
* An exact duplicate (same seq and payload, or same execution id and payload)
  is applied at most once.
* Conflicting content under an existing seq or execution id, with no official
  CORRECTION event, is quarantined. Applied state is not overwritten.
* Only FILL (and CORRECTION of a fill) change holdings. HALT, RESUME and QUOTE
  never create a fill.
* An authoritative event the ledger cannot apply stops the stream and sets
  `needs_reconciliation`; nothing is guessed.
* A stop is part of the checkpoint. With a store attached, the stop flag, the
  quarantined events with their reasons, and the buffer are written to disk,
  so a normal restart comes back stopped. The only way to clear a stop is
  `SequencedProcessor.resume_reconciled`, which needs a clean, complete rebuild.
* With a store attached, `receive` returns a status only after the resulting
  state is on disk. If the write fails it raises CheckpointWriteError, the
  event is not counted as applied, and the cursor does not advance.

Event shapes (dicts, prices as strings):
  {"seq": n, "type": "ORDER_ACCEPTED", "order_id", "symbol", "side", "qty", "limit"?, "tif"?}
  {"seq": n, "type": "FILL", "order_id", "exec_id", "qty", "price"}
  {"seq": n, "type": "CANCEL_ACK", "order_id"}
  {"seq": n, "type": "HALT" | "RESUME", "symbol"}
  {"seq": n, "type": "QUOTE", "symbol", "bids": [[price, size], ...], "asks"?: [...]}
  {"seq": n, "type": "CORRECTION", "ref_exec_id", "price"}
  {"seq": n, "type": "SETTLE"}
"""
from __future__ import annotations

import json
from typing import Dict, List, Optional

from .core import Account, EngineError
from .money import D
from .persist import CheckpointStore, CheckpointWriteError, canonical

TYPES = ("ORDER_ACCEPTED", "FILL", "CANCEL_ACK", "HALT", "RESUME", "QUOTE", "CORRECTION", "SETTLE")


_REQUIRED = {
    "ORDER_ACCEPTED": ("order_id", "symbol", "side", "qty"),
    "FILL": ("order_id", "exec_id", "qty", "price"),
    "CANCEL_ACK": ("order_id",),
    "HALT": ("symbol",), "RESUME": ("symbol",), "QUOTE": ("symbol",),
    "CORRECTION": ("ref_exec_id", "price"), "SETTLE": (),
}


def _is_qty(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x >= 1


def _is_price(x) -> bool:
    try:
        return D(x) > 0
    except Exception:
        return False


def _jsonable(x):
    """A JSON-safe copy for the checkpoint; anything else is kept as its repr."""
    try:
        return json.loads(canonical(x))
    except Exception:
        return {"unserialisable_repr": repr(x)[:500]}


class ReconciliationError(EngineError):
    """A stop could not be cleared because the rebuild is not clean."""


def validate_event(event) -> Optional[str]:
    """Return None if the event is well formed, else a short reason."""
    if not isinstance(event, dict):
        return "not an object"
    seq = event.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        return "seq must be a non-negative whole number"
    t = event.get("type")
    if t not in TYPES:
        return "unknown type %r" % (t,)
    for key in _REQUIRED[t]:
        if key not in event:
            return "missing %s" % key
    for key in ("order_id", "exec_id", "symbol", "ref_exec_id"):
        if key in _REQUIRED[t] and (not isinstance(event[key], str) or not event[key]):
            return "%s must be a non-empty string" % key
    if "qty" in _REQUIRED[t] and not _is_qty(event["qty"]):
        return "qty must be a whole number of at least 1"
    if "price" in _REQUIRED[t] and not _is_price(event["price"]):
        return "price must be a positive decimal given as text"
    if t == "ORDER_ACCEPTED":
        if event["side"] not in ("buy", "sell"):
            return "side must be 'buy' or 'sell', got %r" % (event["side"],)
        if event["side"] == "buy" and not _is_price(event.get("limit")):
            return "a buy needs a positive limit"
        if event.get("limit") is not None and not _is_price(event["limit"]):
            return "limit must be a positive decimal given as text"
        if event.get("tif", "gtc") not in ("gtc", "day"):
            return "tif must be 'gtc' or 'day'"
    if t == "QUOTE":
        for side in ("bids", "asks"):
            if side not in event:
                continue
            if not isinstance(event[side], (list, tuple)):
                return "%s must be a list of [price, size] pairs" % side
            for lv in event[side]:
                if (not isinstance(lv, (list, tuple)) or len(lv) != 2 or not _is_price(lv[0])
                        or not (isinstance(lv[1], int) and not isinstance(lv[1], bool) and lv[1] >= 0)):
                    return "%s must be [price, size] pairs" % side
    return None


class SequencedProcessor:
    def __init__(self, account: Account, last_seq: int, store: Optional[CheckpointStore] = None,
                 journal: Optional[Dict[str, str]] = None):
        self.account = account
        self.last_seq = last_seq
        self.store = store
        self.journal: Dict[str, str] = dict(journal or {})   # seq -> canonical payload
        self.buffer: Dict[int, dict] = {}
        self.quarantine: List[dict] = []
        self.quotes: Dict[str, dict] = {}
        self.needs_reconciliation = False
        self.stop: Optional[dict] = None    # first reason the stream stopped
        self.applied_log: List[int] = []
        self.unsaved = False                # memory holds something the store does not

    # -------------------------------------------------------------- receiving
    def receive(self, event: dict) -> str:
        """Take one event in NETWORK order. Returns what happened to it:
        applied | buffered | duplicate | quarantined | unverifiable | held
        (held = accepted into the buffer while the stream is stopped).

        A malformed event is quarantined and never buffered, so the account is
        untouched and its sequence number stays a gap. A conflict with an
        applied or buffered event stops the stream (`needs_reconciliation`):
        nothing further is applied on a disputed history.
        """
        status = self._receive(event)
        self._persist()
        return status

    def _persist(self) -> None:
        """Write anything the store does not have yet. Raises
        CheckpointWriteError, and stays `unsaved`, if the write fails."""
        if self.store is None or not self.unsaved:
            return
        self._save()
        self.unsaved = False

    def _save(self) -> None:
        try:
            self.store.save(self.checkpoint())
        except CheckpointWriteError:
            raise
        except Exception as exc:
            raise CheckpointWriteError("checkpoint not written: %s" % exc)

    def _stop(self, seq, reason: str) -> None:
        self.needs_reconciliation = True
        if self.stop is None:
            self.stop = {"seq": seq, "reason": reason, "cursor": self.last_seq}
        self.unsaved = True

    def _receive(self, event: dict) -> str:
        try:
            problem = validate_event(event)
            text = None if problem else canonical(event)
        except Exception as exc:   # validation must never throw on hostile input
            problem = "could not be checked or serialised: %s" % exc
        if problem:
            self._quarantine(event, "malformed event: " + problem)
            return "quarantined"
        seq = event["seq"]
        if seq <= self.last_seq:
            known = self.journal.get(str(seq))
            if known is None:
                self._quarantine(event, "sequence at or before the cursor with no journal entry to compare")
                return "unverifiable"
            if known == text:
                return "duplicate"
            reason = "conflicts with the applied event at this sequence; no official correction"
            self._stop(seq, reason)
            self._quarantine(event, reason, conflicts_with=known)
            return "quarantined"
        if seq in self.buffer:
            if canonical(self.buffer[seq]) == text:
                # normally a plain duplicate; after a failed checkpoint write the
                # event is still waiting here, so a retry gets another attempt
                self._drain()
                return "applied" if self.last_seq >= seq else "duplicate"
            reason = "conflicts with a buffered event at this sequence; neither is applied"
            self._stop(seq, reason)
            self._quarantine(event, reason, conflicts_with=canonical(self.buffer[seq]))
            return "quarantined"
        self.buffer[seq] = event
        self.unsaved = True
        self._drain()
        if self.last_seq >= seq:
            return "applied"
        if seq not in self.buffer:
            return "quarantined"
        return "held" if self.needs_reconciliation else "buffered"

    def receive_all(self, events) -> List[str]:
        return [self.receive(e) for e in events]

    def _quarantine(self, event: dict, reason: str, conflicts_with: Optional[str] = None) -> None:
        entry = {"event": event, "reason": reason, "cursor": self.last_seq}
        if conflicts_with is not None:
            entry["conflicts_with"] = conflicts_with   # canonical text of the event already held
        self.quarantine.append(entry)
        self.unsaved = True

    def _drain(self) -> None:
        while not self.needs_reconciliation and (self.last_seq + 1) in self.buffer:
            seq = self.last_seq + 1
            event = self.buffer[seq]
            snapshot = self.account.to_dict()
            quotes = dict(self.quotes)
            try:
                self._apply(event)
                self.account.check_invariants()
            except (EngineError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
                # all-or-nothing: a failed event leaves no trace in the account
                self.account.restore(snapshot)
                self.quotes = quotes
                del self.buffer[seq]
                reason = "authoritative event could not be applied: %s" % exc
                self._stop(seq, reason)
                self._quarantine(event, reason)
                return
            del self.buffer[seq]
            self.last_seq = seq
            self.journal[str(seq)] = canonical(event)
            self.applied_log.append(seq)
            if self.store is not None:
                try:
                    self._save()
                except CheckpointWriteError:
                    # not durable, so not applied: undo it and keep the event waiting
                    self.account.restore(snapshot)
                    self.quotes = quotes
                    self.last_seq = seq - 1
                    del self.journal[str(seq)]
                    self.applied_log.pop()
                    self.buffer[seq] = event
                    self.unsaved = True
                    raise
                self.unsaved = False

    @property
    def complete(self) -> bool:
        """True when nothing is disputed, quarantined or waiting behind a gap."""
        return not self.needs_reconciliation and not self.quarantine and not self.buffer

    # --------------------------------------------------------------- applying
    def _apply(self, e: dict) -> None:
        a = self.account
        t = e["type"]
        if t == "ORDER_ACCEPTED":
            if e["side"] not in ("buy", "sell"):
                raise EngineError("unknown side %r" % (e["side"],))
            if e["side"] == "sell":
                o = a.submit_sell(e["symbol"], e["qty"], e.get("limit"), order_id=e["order_id"],
                                  tif=e.get("tif", "gtc"))
            else:
                o = a.submit_limit_buy(e["symbol"], e["qty"], e["limit"], order_id=e["order_id"],
                                       tif=e.get("tif", "gtc"))
            if o.admitted != e["qty"]:
                raise EngineError("exchange accepted %d but the ledger can only support %d" % (e["qty"], o.admitted))
        elif t == "FILL":
            eid = e["exec_id"]
            if eid in a.executions:
                ex = a.executions[eid]
                same = (ex.order_id == e["order_id"] and ex.qty == e["qty"]
                        and format(ex.price, "f") == format(_dec(e["price"]), "f"))
                if same:
                    return   # same execution id and payload under a new seq: no second posting
                raise EngineError("execution id %s re-used with different content" % eid)
            a.fill(e["order_id"], e["qty"], e["price"], exec_id=eid)
        elif t == "CANCEL_ACK":
            a.ack_cancel(e["order_id"])
        elif t == "HALT":
            a.halted.add(e["symbol"])
        elif t == "RESUME":
            a.halted.discard(e["symbol"])
        elif t == "QUOTE":
            self.quotes[e["symbol"]] = {"seq": e["seq"], "bids": e.get("bids", []), "asks": e.get("asks", [])}
        elif t == "CORRECTION":
            a.correct_fill(e["ref_exec_id"], e["price"])
        elif t == "SETTLE":
            a.settle()

    # ------------------------------------------------------------ persistence
    def checkpoint(self) -> dict:
        return {"account": self.account.to_dict(), "last_seq": self.last_seq,
                "journal": dict(self.journal), "quotes": self.quotes,
                "integrity": {
                    "needs_reconciliation": self.needs_reconciliation,
                    "stop": self.stop,
                    "quarantine": [dict(q, event=_jsonable(q["event"])) for q in self.quarantine],
                    "buffer": {str(k): self.buffer[k] for k in sorted(self.buffer)},
                }}

    @staticmethod
    def from_checkpoint(state: dict, store: Optional[CheckpointStore] = None) -> "SequencedProcessor":
        p = SequencedProcessor(Account.from_dict(state["account"]), state["last_seq"], store, state["journal"])
        p.quotes = dict(state.get("quotes", {}))
        integrity = state.get("integrity") or {}
        p.needs_reconciliation = bool(integrity.get("needs_reconciliation", False))
        p.stop = integrity.get("stop")
        p.quarantine = [dict(q) for q in integrity.get("quarantine", [])]
        p.buffer = {int(k): v for k, v in integrity.get("buffer", {}).items()}
        return p

    @staticmethod
    def restart(store: CheckpointStore) -> "SequencedProcessor":
        """Load the last durable checkpoint (digest-verified). A stop, its
        quarantined events and the buffer come back exactly as saved, so a
        stopped stream stays stopped. Replaying the authoritative stream is
        safe: the journal turns already-applied events into no-ops."""
        return SequencedProcessor.from_checkpoint(store.load(), store)

    @staticmethod
    def resume_reconciled(store: CheckpointStore, good_checkpoint: dict, log_events,
                          expected_last_seq: int) -> "SequencedProcessor":
        """The only way to clear a stop. Rebuilds from a known-good (clean)
        checkpoint and the authoritative log, and requires the rebuild to be
        complete and to reach exactly `expected_last_seq`. Only then is the
        clean state written to `store` and a running processor returned.
        Otherwise raises ReconciliationError and the store is left as it was.
        """
        p = rebuild(good_checkpoint, log_events)
        if p.buffer:
            raise ReconciliationError("sequence gap: next needed is %d but the log holds %s"
                                      % (p.last_seq + 1, sorted(p.buffer)))
        if p.needs_reconciliation or p.quarantine:
            why = p.quarantine[0]["reason"] if p.quarantine else (p.stop or {}).get("reason")
            raise ReconciliationError("the rebuild is not clean: %s" % why)
        if p.last_seq != expected_last_seq:
            raise ReconciliationError("rebuild reaches seq %d, expected %d" % (p.last_seq, expected_last_seq))
        p.store = store
        p._save()
        return p

    def view(self) -> dict:
        v = self.account.summary()
        v["last_seq"] = self.last_seq
        return v


def _dec(x):
    return D(x)


def rebuild(good_checkpoint: dict, log_events) -> SequencedProcessor:
    """Rebuild state from a known-good checkpoint plus the authoritative log.
    Check `.complete` before trusting the result."""
    p = SequencedProcessor.from_checkpoint(good_checkpoint)
    for e in sorted(log_events, key=lambda x: x.get("seq", -1) if isinstance(x, dict) and isinstance(x.get("seq"), int) else -1):
        p.receive(e)
    return p


def reconcile(observed: dict, good_checkpoint: Optional[dict], log_events=None,
              expected_last_seq: Optional[int] = None) -> dict:
    """Compare an observed (possibly torn) state view with a rebuild.

    observed: a view like SequencedProcessor.view(); keys that are not visible
    (for example fee flags after a torn write) may simply be absent.
    expected_last_seq: if the authority says how far the log should reach, a
    shorter rebuild is treated as incomplete.

    Returns {"status", "differences", "adopt", "reason"}:
      reconciled    the rebuild is complete and matches every visible key
      mismatch      the rebuild is complete; differences listed; adopt the rebuild
      rebuilt_unverified  the rebuild is complete but `observed` shares no key
                    with it, so nothing was compared; `adopt` is the rebuild
      unreconciled  nothing can be proven: no good checkpoint or log, or the
                    rebuild is incomplete (a sequence gap, a quarantined or
                    unappliable event). `adopt` is None. Hold new orders and
                    published valuations until the authority confirms.
    """
    def fail(reason):
        return {"status": "unreconciled", "differences": None, "adopt": None, "reason": reason}

    if good_checkpoint is None or log_events is None:
        return fail("no known-good checkpoint or no authoritative log")
    p = rebuild(good_checkpoint, log_events)
    if p.buffer:
        return fail("sequence gap: next needed is %d but the log holds %s" % (p.last_seq + 1, sorted(p.buffer)))
    if p.quarantine or p.needs_reconciliation:
        return fail("the log contains quarantined or unappliable events: %s" % p.quarantine[0]["reason"])
    if expected_last_seq is not None and p.last_seq != expected_last_seq:
        return fail("rebuild reaches seq %d, expected %d" % (p.last_seq, expected_last_seq))
    rebuilt = p.view()
    shared = [k for k in observed if k in rebuilt]
    diffs = {k: {"observed": observed[k], "rebuilt": rebuilt[k]} for k in shared if observed[k] != rebuilt[k]}
    unknown = sorted(k for k in rebuilt if k not in observed)
    status = "mismatch" if diffs else ("reconciled" if shared else "rebuilt_unverified")
    return {"status": status, "differences": diffs, "not_visible_in_observed": unknown,
            "adopt": rebuilt, "reason": None}

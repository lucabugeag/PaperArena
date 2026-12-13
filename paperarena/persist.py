"""Durable checkpoints.

One checkpoint file holds the account state, the applied-event cursor and the
deduplication journal TOGETHER, with a SHA-256 digest over all of it. It is
written to a temporary file, flushed, fsynced and then moved into place with
os.replace, so a reader sees either the old checkpoint or the new one.

That is what makes restart safe: balances can never be saved without the
cursor that says which events produced them.
"""
from __future__ import annotations

import hashlib
import json
import os


class TornCheckpointError(Exception):
    """The checkpoint on disk is missing, unreadable or fails its digest."""


class CheckpointWriteError(Exception):
    """A checkpoint could not be written. The previous checkpoint, if any, is
    still the one on disk; nothing newer is durable."""


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def digest(state: dict) -> str:
    return hashlib.sha256(canonical(state).encode("utf-8")).hexdigest()


class CheckpointStore:
    def __init__(self, path: str):
        self.path = path

    def exists(self) -> bool:
        return os.path.exists(self.path)

    def save(self, state: dict) -> None:
        """Write the checkpoint or raise CheckpointWriteError. Returning
        normally is the only signal that the new state is on disk. On failure
        the previous checkpoint file is untouched; the half-written temporary
        file is never read by load()."""
        tmp = self.path + ".tmp"
        try:
            text = canonical({"state": state, "sha256": digest(state)})
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except (OSError, TypeError, ValueError) as exc:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise CheckpointWriteError("checkpoint not written to %s: %s" % (self.path, exc))

    def load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                payload = json.load(f)
            state = payload["state"]
            stored = payload["sha256"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise TornCheckpointError("checkpoint unreadable: %s" % exc)
        if digest(state) != stored:
            raise TornCheckpointError(
                "checkpoint digest mismatch: balances, cursor or journal were not written together; "
                "rebuild from a known-good checkpoint and the authoritative log")
        return state

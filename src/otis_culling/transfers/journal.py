"""Flush JSONL first. The per-transaction SQLite summary can be rebuilt from it."""
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from .windows_locks import transaction_lock

from .preflight import _reject_reparse


def validate_transaction_id(tx_id):
    if not isinstance(tx_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", tx_id):
        raise ValueError("INVALID_TRANSACTION_ID")


class TornJournal(ValueError):
    def __init__(self, events):
        super().__init__("INCOMPLETE_FINAL_JOURNAL_RECORD")
        self.events = events


def read_events(root, tx_id):
    validate_transaction_id(tx_id)
    path = Path(root) / (tx_id + ".jsonl")
    _reject_reparse(path)
    if not path.exists():
        return []
    events = []
    with path.open("rb") as stream:
        for expected, line in enumerate(stream, 1):
            if not line.endswith(b"\n"):
                try:
                    tail = line.decode("utf-8")
                    json.loads(tail)
                except json.JSONDecodeError as exc:
                    if (events and tail.startswith("{") and
                            (exc.pos == len(tail.rstrip()) or exc.msg.startswith("Unterminated string"))):
                        raise TornJournal(events) from exc
                    raise ValueError("CORRUPTED_TRANSFER_JOURNAL") from exc
                raise ValueError("UNTERMINATED_COMPLETE_JOURNAL_RECORD")
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("seq") != expected:
                raise ValueError("NONMONOTONIC_TRANSFER_JOURNAL")
            if not isinstance(event.get("stage"), str):
                raise ValueError("CORRUPTED_TRANSFER_JOURNAL")
            events.append(event)
    return events


TERMINAL_STAGES = {"COMMITTED", "MOVE_COMMITTED", "RESTORED", "ORIGINALS_RECOVERED",
                   "ORIGINALS_RECOVERED_DEGRADED"}


def latest_event(events):
    """Project historical error-handler tails without altering the original journal."""
    final = events[-1]
    if (len(events) >= 2 and final["stage"] in ("PARTIAL", "ABORTED")
            and events[-2]["stage"] in TERMINAL_STAGES):
        return {**events[-2], "seq": final["seq"]}
    return final


class TransferJournal:
    def __init__(self, root: Path, tx_id: str):
        self.root = Path(root)
        self.tx_id = tx_id
        events = read_events(root, tx_id)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / (tx_id + ".jsonl")
        self._sequence = len(events)
        if events:
            self._index_flushed(latest_event(events))

    def _index_flushed(self, event):
        try:
            self._index(event)
        except (OSError, ValueError, sqlite3.Error):
            if event["stage"] not in TERMINAL_STAGES:
                raise
            logging.getLogger(__name__).warning(
                "Durable %s for %s. SQLite summary needs replay.", event["stage"], self.tx_id,
                exc_info=True)

    def _index(self, event):
        index = self.root / "transactions.sqlite3"
        _reject_reparse(index)
        with transaction_lock(self.root / ".index-guard", "writer", wait=True):
            if not index.exists():
                self._rebuild_index(index)
            try:
                with closing(sqlite3.connect(index, timeout=5)) as db, db:
                    self._store_row(db, self.tx_id, event)
            except sqlite3.DatabaseError as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 255
                bad_file = code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
                missing_table = code == sqlite3.SQLITE_ERROR and str(exc) == "no such table: transactions"
                if not (bad_file or missing_table):
                    raise
                self._rebuild_index(index, quarantine=True)

    @staticmethod
    def _store_row(db, tx_id, event):
        db.execute("""
            INSERT INTO transactions(tx_id, seq, stage) VALUES (?, ?, ?)
            ON CONFLICT(tx_id) DO UPDATE SET seq=excluded.seq, stage=excluded.stage
            WHERE excluded.seq >= transactions.seq
        """, (tx_id, event["seq"], event["stage"]))

    def _rebuild_index(self, index, *, quarantine=False):
        token = uuid4().hex
        fresh = index.with_name("index-rebuild-" + token + ".tmp")
        with closing(sqlite3.connect(fresh)) as db, db:
            db.execute("CREATE TABLE transactions(tx_id TEXT PRIMARY KEY, seq INTEGER NOT NULL, stage TEXT NOT NULL)")
            for path in self.root.glob("*.jsonl"):
                try:
                    events = read_events(self.root, path.stem)
                except (ValueError, UnicodeError):
                    # A damaged authoritative log stays visible in recovery inventory.
                    continue
                if events:
                    self._store_row(db, path.stem, latest_event(events))
        if quarantine:
            # Preserve the original database and any recovery sidecars byte-for-byte.
            backup = index.with_name(index.name + ".corrupt-" + token)
            for suffix in ("-wal", "-shm", "-journal", ""):
                original = Path(str(index) + suffix)
                _reject_reparse(original)
                if original.exists():
                    original.rename(Path(str(backup) + suffix))
        os.replace(fresh, index)

    def append(self, stage, *, member=None, extra=None):
        event = {"seq": self._sequence + 1, "at": datetime.now(timezone.utc).isoformat(),
                 "stage": stage, "member": member, "extra": extra or {}}
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self._sequence = event["seq"]
        self._index_flushed(event)

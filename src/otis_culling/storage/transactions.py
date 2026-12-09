"""Join an owning SQLite write transaction or create one for standalone calls."""
from contextlib import contextmanager
import sqlite3


@contextmanager
def atomic_write(db: sqlite3.Connection):
    if db.in_transaction:
        yield
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise

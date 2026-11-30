from contextlib import contextmanager
import sqlite3
import time


@contextmanager
def read_snapshot(store, deadline, timeout=0.05):
    db = sqlite3.connect(store.path.resolve().as_uri() + "?mode=ro", uri=True,
                         isolation_level=None, timeout=timeout)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        db.execute("BEGIN")
        yield db
    finally:
        db.close()

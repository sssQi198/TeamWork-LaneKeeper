"""SQLite connections and the ``PRAGMA user_version`` migration runner.

Thread rules (plan section 3.2):

- Open a connection, use it, and close it. Concurrent requests and tasks must
  not share a connection. At any moment only one thread may use a connection.
- This process requires ``sqlite3.threadsafety == 3`` (SQLite serialized mode).
  ``connect`` sets ``check_same_thread=False`` only after that check, so the
  same connection may be created, used, and closed on different threads as
  long as those steps do not overlap. FastAPI does that for one request: a
  sync dependency and the endpoint can run on different thread-pool threads.
- Do not store a connection on ``app.state`` or pass it to another task while
  this request is still using it.
- From ``async def`` code (WebSocket handlers, the assistant, the scheduler),
  do the whole open/use/close inside the function you pass to
  ``asyncio.to_thread``. Do not touch the connection on the event loop, and
  do not hand a live connection into ``to_thread`` from another thread::

      def load_group(data_dir, common, group_id):
          db = open_group_db(data_dir, common, group_id)
          try:
              return db.execute("SELECT ...").fetchall()
          finally:
              db.close()

      rows = await asyncio.to_thread(load_group, data_dir, common, group_id)

Adding a migration in a later milestone:

1. Write ``def migration_vN(conn)`` that upgrades from version N-1 to N.
   Use parameterized SQL. Do not ``BEGIN``, ``COMMIT``, or set
   ``PRAGMA user_version`` inside the function.
2. Append it to ``MIGRATIONS`` in ``common.py`` or ``group.py``. Never edit
   a function that has already shipped.
3. The version number is the 1-based index. On open, pending steps run in
   order. Each step takes a write lock and then re-reads ``user_version``,
   so two connections upgrading the same file run each step only once.
"""

import sqlite3
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from pathlib import Path

from harness.errors import DatabaseError

Migration = Callable[[sqlite3.Connection], None]

BUSY_TIMEOUT_MS = 5000


def ensure_sqlite_threadsafety() -> None:
    """Refuse to run unless one connection may be used by threads in turn."""
    if sqlite3.threadsafety != 3:
        raise DatabaseError(
            f"SQLite 线程安全级别是 {sqlite3.threadsafety}，需要 3（serialized）。"
            "当前构建不能在不同线程之间先后使用同一个连接。"
        )


def connect(path: Path) -> sqlite3.Connection:
    """Open a database file, creating parent directories when needed.

    The caller must close the connection, including when an error is raised
    after this function returns. ``check_same_thread`` is off because startup
    already required serialized SQLite; still do not use the connection from
    two threads at the same time.
    """
    ensure_sqlite_threadsafety()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        path,
        isolation_level=None,
        timeout=BUSY_TIMEOUT_MS / 1000,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            raise DatabaseError(f"failed to enable WAL journal mode (got {mode})")
        conn.execute("PRAGMA foreign_keys=ON")
        foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        if int(foreign_keys) != 1:
            raise DatabaseError("foreign keys are not enabled")
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    except Exception:
        conn.close()
        raise
    return conn


def user_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0])


def migrate(conn: sqlite3.Connection, steps: Sequence[Migration]) -> None:
    """Apply missing steps. Re-read the version after taking the write lock."""
    target = len(steps)
    current = user_version(conn)
    if current > target:
        raise DatabaseError(
            f"database user_version {current} is newer than this code supports ({target})"
        )
    while current < target:
        with transaction(conn):
            current = user_version(conn)
            if current > target:
                raise DatabaseError(
                    f"database user_version {current} is newer than this code supports ({target})"
                )
            if current >= target:
                break
            steps[current](conn)
            # user_version does not accept a bound parameter.
            conn.execute(f"PRAGMA user_version = {current + 1}")
            current += 1


@contextmanager
def transaction(conn: sqlite3.Connection):
    """Run a write transaction. The connection must be in autocommit mode."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

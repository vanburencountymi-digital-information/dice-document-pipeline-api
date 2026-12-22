import contextlib
from types import TracebackType
from typing import Self

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.base.base import BaseDatabaseWrapper

# The ASCII bytes of "localbkf": an arbitrary id for this one lock. Do not change it while a
# run could be live, or the old and new runs would hold different locks and could overlap.
POSTGRES_BACKFILL_LOCK_KEY = 0x6C6F63616C626B66


# The commands that take the lock; the refusal names them all.
LOCKING_COMMANDS = (
    "remediate_manifest_pdfs_local",
    "export_backfilled_remediations_to_zip",
    "import_backfilled_remediations_from_zip",
)
LOCKED_MESSAGE = (
    f"Another backfill run ({', '.join(LOCKING_COMMANDS[:-1])} or {LOCKING_COMMANDS[-1]}) "
    "is already going."
)


class BackfillLocked(Exception):
    """Another backfill run (remediate, export or import) holds the lock."""


class BackfillLockLost(Exception):
    """This run's lock session ended, so nothing stops a second run starting. Stop now."""


class BackfillLock:
    """One backfill run at a time, using a Postgres advisory lock. The remediate, export and
    import commands all take it.

    The lock lives on its own database connection, not Django's default one. The pipeline
    closes the default connection between steps (`drop_connection_if_safe`, DIC-2416), and a
    lock dies with its connection, so a lock on the default one would vanish mid-run. If this
    process is killed, Postgres ends the connection and frees the lock by itself.

    Use as `with BackfillLock() as lock:`; it raises `BackfillLocked` if another run has it.
    Call `lock.assert_held()` between files to notice a lost lock.
    """

    def __init__(self) -> None:
        self._connection: BaseDatabaseWrapper | None = None

    def __enter__(self) -> Self:
        connection = connections.create_connection(DEFAULT_DB_ALIAS)
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_try_advisory_lock(%s)", [POSTGRES_BACKFILL_LOCK_KEY])
                acquired = cursor.fetchone()[0]
        except BaseException:
            connection.close()
            raise
        if not acquired:
            connection.close()
            raise BackfillLocked(LOCKED_MESSAGE)
        self._connection = connection
        return self

    def assert_held(self) -> None:
        """Raises `BackfillLockLost` if the lock session has ended."""
        if self._connection is None:
            raise BackfillLockLost("The lock was never taken.")
        try:
            with self._connection.cursor() as cursor:
                cursor.execute(
                    "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted "
                    "AND pid = pg_backend_pid() AND classid = %s AND objid = %s",
                    # Postgres stores a bigint key as two 32-bit halves.
                    [POSTGRES_BACKFILL_LOCK_KEY >> 32, POSTGRES_BACKFILL_LOCK_KEY & 0xFFFFFFFF],
                )
                held = cursor.fetchone() is not None
        except Exception as error:
            raise BackfillLockLost("The database connection holding the lock was lost.") from error
        if not held:
            raise BackfillLockLost("The database no longer shows this run holding the lock.")

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            # Closing ends the session, which frees the lock. If the session is already gone
            # there is nothing to free.
            with contextlib.suppress(Exception):
                connection.close()

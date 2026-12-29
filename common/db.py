import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps

from django.db import OperationalError, connection, transaction

LOGGER = logging.getLogger(__name__)


def drop_connection_if_safe() -> bool:
    """Closes the DB connection so the next query opens a fresh one. Returns whether it did.

    Long steps (OCR) can outlive the connection: the database host may close idle
    connections (e.g. scale-to-zero) or restart. Django reconnects lazily, so closing is
    cheap. Inside a transaction the connection can't be swapped, so this does nothing and
    returns False.
    """
    if connection.in_atomic_block:
        return False
    connection.close()
    return True


def retry_on_lost_connection[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """Retries `func` once on a fresh connection if it fails with `OperationalError`.

    Only for calls that are safe to repeat (reads, upserts, saves of the same values). This also
    catches errors that aren't a lost connection, such as deadlocks; repeating is still fine
    for those. Inside a transaction there's no retry and the error surfaces.
    """

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return func(*args, **kwargs)
        except OperationalError:
            if not drop_connection_if_safe():
                raise
            LOGGER.warning("DB connection lost in %s, retrying once", func.__qualname__)
            return func(*args, **kwargs)

    return wrapper


@contextmanager
def repeatable_read_snapshot() -> Iterator[None]:
    """Takes: nothing. Yields: nothing; the block runs as one transaction in which every read
    sees the same moment of the database, so related queries (a row and its children) cannot
    disagree.

    Use it for reads only, and leave the block before slow work so the connection is not held
    open. Postgres can set this only at the start of a transaction, so inside one that is
    already open it changes nothing and the block uses that transaction's level.
    """
    already_in_transaction = connection.in_atomic_block
    with transaction.atomic():
        if not already_in_transaction:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        yield

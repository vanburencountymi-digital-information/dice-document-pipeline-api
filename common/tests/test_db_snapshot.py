from django.db import connection
from django.test import TransactionTestCase

from common.db import repeatable_read_snapshot


def current_isolation_level() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SHOW transaction_isolation")
        return cursor.fetchone()[0]


class RepeatableReadSnapshotTests(TransactionTestCase):
    """`TransactionTestCase`, not `TestCase`: the isolation level can only be set at the start of
    a real transaction, and `TestCase` has already started one."""

    def test_reads_inside_it_share_one_snapshot(self) -> None:
        with repeatable_read_snapshot():
            self.assertEqual(current_isolation_level(), "repeatable read")

    def test_the_level_goes_back_to_normal_afterwards(self) -> None:
        with repeatable_read_snapshot():
            pass

        self.assertEqual(current_isolation_level(), "read committed")

    def test_inside_a_transaction_that_is_already_open_it_does_not_try_to_change_the_level(
        self,
    ) -> None:
        # Postgres refuses to change the level after a transaction has run a query.
        from django.db import transaction

        with transaction.atomic(), repeatable_read_snapshot():
            self.assertEqual(current_isolation_level(), "read committed")

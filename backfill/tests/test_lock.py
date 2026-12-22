from django.db import connection
from django.test import TestCase

from backfill.lock import BackfillLock, BackfillLocked, BackfillLockLost
from backfill.tests.helpers import advisory_lock_holder_pid, database_session_count


class BackfillLockTests(TestCase):
    def test_a_second_holder_is_refused_while_the_first_holds_it(self) -> None:
        with BackfillLock(), self.assertRaises(BackfillLocked):
            BackfillLock().__enter__()

    def test_the_refusal_names_every_command_that_takes_the_lock(self) -> None:
        with BackfillLock(), self.assertRaises(BackfillLocked) as raised:
            BackfillLock().__enter__()

        for command in (
            "remediate_manifest_pdfs_local",
            "export_backfilled_remediations_to_zip",
            "import_backfilled_remediations_from_zip",
        ):
            self.assertIn(command, str(raised.exception))

    def test_the_lock_is_free_again_after_the_block_ends(self) -> None:
        with BackfillLock():
            pass

        with BackfillLock():
            pass

    def test_the_lock_is_released_when_the_block_raises(self) -> None:
        with self.assertRaises(RuntimeError), BackfillLock():
            raise RuntimeError("boom")

        with BackfillLock():
            pass

    def test_a_refused_attempt_does_not_leave_a_connection_open(self) -> None:
        with BackfillLock():
            sessions = database_session_count()

            with self.assertRaises(BackfillLocked):
                BackfillLock().__enter__()

            self.assertEqual(database_session_count(), sessions)

    def test_the_lock_is_not_held_by_the_default_connection(self) -> None:
        # `process_remediation` closes the default connection between steps. A lock on it
        # would vanish mid-run, so the lock must live on its own session.
        with BackfillLock():
            holder = advisory_lock_holder_pid()

            self.assertIsNotNone(holder)
            self.assertNotEqual(holder, connection.connection.info.backend_pid)

    def test_assert_held_passes_while_the_lock_is_held(self) -> None:
        with BackfillLock() as lock:
            lock.assert_held()

    def test_assert_held_raises_when_the_lock_session_was_killed(self) -> None:
        with BackfillLock() as lock:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_terminate_backend(%s)", [advisory_lock_holder_pid()])

            with self.assertRaises(BackfillLockLost):
                lock.assert_held()

    def test_leaving_the_block_after_the_session_was_killed_does_not_raise(self) -> None:
        with BackfillLock(), connection.cursor() as cursor:
            cursor.execute("SELECT pg_terminate_backend(%s)", [advisory_lock_holder_pid()])

    def test_the_default_connection_keeps_its_own_session(self) -> None:
        before = connection.connection.info.backend_pid

        with BackfillLock():
            pass

        self.assertEqual(connection.connection.info.backend_pid, before)
        self.assertTrue(connection.is_usable())

import tempfile

from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings

# Keys no reader may ever follow out of its folder or bucket, or read as two names for one file.
HOSTILE_KEYS = [
    ("parent_segments", "../../etc/passwd"),
    ("nested_parent_segment", "docs/../../secret.pdf"),
    ("absolute_path", "/etc/passwd"),
    ("empty", ""),
    ("only_dots", ".."),
    ("null_byte", "a.pdf\x00.txt"),
    ("windows_separator", "..\\..\\secret.pdf"),
    ("empty_segment", "uploads//a.pdf"),
    ("dot_segment", "./uploads/a.pdf"),
    ("trailing_slash", "uploads/"),
    ("newline", "uploads/a\nb.pdf"),
    ("carriage_return", "uploads/a\rb.pdf"),
    ("tab", "uploads/a\tb.pdf"),
    ("bell", "uploads/a\x07b.pdf"),
    ("delete_character", "uploads/a\x7fb.pdf"),
    ("c1_next_line", "uploads/a\x85b.pdf"),
    ("unicode_line_separator", "uploads/a\u2028b.pdf"),
]


def advisory_lock_holder_pid() -> int | None:
    """The database session that holds the backfill advisory lock, or None. Asked from the
    default connection, which is never the holder."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted AND pid <> %s",
            [connection.connection.info.backend_pid],
        )
        row = cursor.fetchone()
    return row[0] if row else None


def database_session_count() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
        return cursor.fetchone()[0]


def use_temporary_storage(test_case: TestCase) -> None:
    """Takes: a running test. Sends stored files to a temporary folder for the length of the
    test, whatever storage the environment configures (a bucket locally, a folder in CI)."""
    media = tempfile.TemporaryDirectory()
    test_case.addCleanup(media.cleanup)
    override = override_settings(
        MEDIA_ROOT=media.name,
        STORAGES={
            **settings.STORAGES,
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        },
    )
    override.enable()
    test_case.addCleanup(override.disable)

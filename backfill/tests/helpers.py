import hashlib
import io
import json
import tempfile
import warnings
import zipfile
from typing import Any
from uuid import uuid4

from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings

from accounts.models import ServiceAccount
from backfill.bundle.layout import (
    BUNDLE_FORMAT_VERSION,
    BundleManifestKey,
    BundleMember,
    EntryKey,
    FileEntryKey,
    FileRole,
    VersionKey,
)
from remediation.models import Remediation, RemediationArtifact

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


class BundleBuilder:
    """Lays out an export bundle in memory the way `ExportService` does (ADR 0047), so a test can
    change one thing in `manifest`, `members` or `extra_members` and then `build()` a zip with
    exactly that wrong. `add_document` returns the entry it added, to change before building.
    A zip's bytes are not a model, so this is a helper and not a factory."""

    def __init__(self, account: ServiceAccount, *, pipeline: str) -> None:
        self.manifest: dict[str, Any] = {
            BundleManifestKey.FORMAT_VERSION: BUNDLE_FORMAT_VERSION,
            BundleManifestKey.EXPORTED_AT: "2026-12-23T09:30:00Z",
            BundleManifestKey.SERVICE_ACCOUNT: {
                "id": account.id,
                "name": account.name,
                "organization": account.organization.name,
            },
            BundleManifestKey.VERSIONS: {
                VersionKey.PIPELINE: pipeline,
                VersionKey.OPENDATALOADER_PDF: "2.6.0",
                VersionKey.VERAPDF: ["1.28.1"],
            },
            BundleManifestKey.UNFINISHED_SKIPPED: 0,
            BundleManifestKey.REMEDIATIONS: [],
        }
        self.pipeline = pipeline
        self.members: dict[str, bytes] = {}
        # Written after the real members, as given, even if the name repeats or is a folder.
        self.extra_members: list[tuple[str, bytes]] = []

    def add_document(
        self,
        *,
        document_id: str | None = None,
        original: bytes | None = None,
        final: bytes | None = b"%PDF final",
        **changes: Any,
    ) -> dict[str, Any]:
        """Takes: an id (default: a new one), the original's and final's bytes (`final=None`: no
        final PDF), and changes to the entry. Returns: the entry, already in the manifest."""
        document_id = document_id or str(uuid4())
        original = original if original is not None else f"%PDF original {document_id}".encode()
        entry: dict[str, Any] = {
            "id": document_id,
            "status": Remediation.JobStatus.COMPLIANT,
            "content_hash": hashlib.sha256(original).hexdigest(),
            "original_filename": "document.pdf",
            "error": "",
            "pipeline_version": self.pipeline,
            "created_at": "2026-12-01T10:00:00Z",
            "started_at": "2026-12-01T10:00:05Z",
            "completed_at": "2026-12-01T10:03:00Z",
            EntryKey.ARTIFACTS: [
                {
                    "step": RemediationArtifact.Step.PRECHECK,
                    "status": RemediationArtifact.StepStatus.COMPLETED,
                    "error": "",
                    "created_at": "2026-12-01T10:00:06Z",
                }
            ],
            EntryKey.VERIFICATION_RESULTS: [],
            EntryKey.CONTENT_CHECK: None,
            EntryKey.FILES: {
                FileRole.ORIGINAL: self._add_file(document_id, FileRole.ORIGINAL, original),
                FileRole.FINAL: (
                    self._add_file(document_id, FileRole.FINAL, final)
                    if final is not None
                    else None
                ),
            },
        }
        entry.update(changes)
        self.manifest[BundleManifestKey.REMEDIATIONS].append(entry)
        return entry

    def _add_file(self, document_id: str, role: FileRole, content: bytes) -> dict[str, Any]:
        path = role.member_path(document_id)
        self.members[path] = content
        return {
            FileEntryKey.PATH: path,
            FileEntryKey.SHA256: hashlib.sha256(content).hexdigest(),
            FileEntryKey.SIZE: len(content),
        }

    def build(self) -> io.BytesIO:
        """Returns: the zip, rewound to its start."""
        buffer = io.BytesIO()
        with warnings.catch_warnings(), zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as bundle:
            warnings.simplefilter("ignore")  # a repeated name is the point of one test
            for name, content in [*self.members.items(), *self.extra_members]:
                bundle.writestr(name, content)
            bundle.writestr(
                BundleMember.MANIFEST,
                json.dumps(self.manifest).encode(),
                compress_type=zipfile.ZIP_DEFLATED,
            )
        buffer.seek(0)
        return buffer

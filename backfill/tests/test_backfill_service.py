import hashlib
import io
import tempfile
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import BinaryIO
from unittest.mock import MagicMock, create_autospec, patch

from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from backfill.adapters.base import FileReaderAdapter, FileReadError
from backfill.adapters.local_folder import FolderAdapter
from backfill.lock import BackfillLock, BackfillLocked, BackfillLockLost
from backfill.manifest.types import ManifestError
from backfill.models import BackfillRow, BackfillRowStatus
from backfill.services.backfill_service import (
    HASH_MISMATCH_REASON,
    BackfillService,
    StopReason,
    WorkerBusy,
)
from backfill.tests.factories import BackfillRowFactory
from backfill.tests.helpers import advisory_lock_holder_pid
from remediation.models import Remediation
from remediation.services.remediation_service import RemediationService
from remediation.services.task_queue_service import TaskQueueService
from remediation.tasks import process_remediation
from remediation.tests.factories import PdfUploadFactory, RemediationFactory

JobStatus = Remediation.JobStatus
MANIFEST_ID = "a" * 64


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class TrackingReader(FileReaderAdapter):
    """Hands out in-memory files and remembers the last one, so a test can see it was closed."""

    def __init__(self, content: bytes | None) -> None:
        self.content = content
        self.handle: io.BytesIO | None = None

    @property
    def name(self) -> str:
        return "Tracking Reader"

    def _open(self, key: str) -> BinaryIO:
        if self.content is None:
            raise FileReadError("File not found in the source folder.")
        self.handle = io.BytesIO(self.content)
        return self.handle


class BackfillServiceTestCase(TestCase):
    """Real database, real `RemediationService`, a real folder of files. Only the pipeline is
    replaced (it needs Java, OCR and verapdf), by a function that finishes the job."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        media = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(media.cleanup)
        self.folder = Path(folder.name)
        # Files go to a temporary folder whatever storage the environment configures.
        override = override_settings(
            MEDIA_ROOT=media.name,
            STORAGES={
                **settings.STORAGES,
                "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            },
        )
        override.enable()
        self.addCleanup(override.disable)
        self.account = ServiceAccountFactory()
        self.runner = self.pipeline_finishing_as(JobStatus.COMPLIANT)

    def pipeline_finishing_as(self, status: str) -> MagicMock:
        def run(remediation_id: str) -> None:
            Remediation.objects.filter(pk=remediation_id).update(status=status)

        return MagicMock(side_effect=run)

    def write_pdf(self, key: str, content: bytes = b"%PDF-1.4 one") -> None:
        path = self.folder / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def make_service(
        self,
        *,
        reader: FileReaderAdapter | None = None,
        runner: Callable[[str], None] | None = None,
        now: Callable[[], object] | None = None,
    ) -> BackfillService:
        kwargs = {}
        if now is not None:
            kwargs["now"] = now
        return BackfillService(
            reader or FolderAdapter(self.folder),
            run_pipeline=runner or self.runner,
            **kwargs,
        )

    def make_row(self, key: str = "a.pdf", **fields: object) -> BackfillRow:
        fields.setdefault("service_account", self.account)
        return BackfillRowFactory(file_source_key=key, **fields)

    def make_rows(self, count: int, *, write_files: bool = True) -> list[BackfillRow]:
        rows = []
        for number in range(1, count + 1):
            key = f"file-{number}.pdf"
            if write_files:
                self.write_pdf(key, f"%PDF-1.4 file {number}".encode())
            rows.append(self.make_row(key, sequence=number, manifest_sha256=MANIFEST_ID))
        return rows

    def statuses(self) -> dict[int, str]:
        return dict(BackfillRow.objects.values_list("sequence", "status"))


class LoadManifestTests(BackfillServiceTestCase):
    def write_manifest(self, *lines: str, name: str = "manifest.csv") -> Path:
        path = self.folder / name
        path.write_text("".join(f"{line}\n" for line in lines))
        return path

    def test_loads_one_pending_row_per_line_for_the_account(self) -> None:
        path = self.write_manifest(f"1,docs/a.pdf,77,{sha256(b'x')}", "2,b.pdf,,")

        result = self.make_service().load_manifest(path, self.account)

        self.assertFalse(result.manifest_already_in_database)
        self.assertEqual(result.row_count, 2)
        self.assertEqual(result.manifest_sha256, sha256(path.read_bytes()))
        first, second = BackfillRow.objects.order_by("sequence")
        self.assertEqual(
            (first.sequence, first.file_source_key, first.external_attachment_id),
            (1, "docs/a.pdf", "77"),
        )
        self.assertEqual(first.content_hash, sha256(b"x"))
        self.assertEqual(second.external_attachment_id, "")
        self.assertEqual(
            {first.status, second.status, first.service_account, second.service_account},
            {BackfillRowStatus.PENDING, self.account},
        )

    def test_loading_the_same_file_again_adds_nothing(self) -> None:
        path = self.write_manifest("1,a.pdf,,", "2,b.pdf,,")
        service = self.make_service()
        service.load_manifest(path, self.account)

        again = service.load_manifest(path, self.account)

        self.assertTrue(again.manifest_already_in_database)
        self.assertEqual(BackfillRow.objects.count(), 2)

    def test_reloading_keeps_the_progress_already_made(self) -> None:
        path = self.write_manifest("1,a.pdf,,")
        service = self.make_service()
        service.load_manifest(path, self.account)
        BackfillRow.objects.update(status=BackfillRowStatus.FAILED, error="earlier problem")

        service.load_manifest(path, self.account)

        row = BackfillRow.objects.get()
        self.assertEqual((row.status, row.error), (BackfillRowStatus.FAILED, "earlier problem"))

    def test_a_changed_file_is_a_new_manifest_and_leaves_the_old_rows_alone(self) -> None:
        service = self.make_service()
        old = service.load_manifest(self.write_manifest("1,a.pdf,,"), self.account)

        new = service.load_manifest(
            self.write_manifest("1,a.pdf,,", "2,b.pdf,,", name="changed.csv"), self.account
        )

        self.assertNotEqual(old.manifest_sha256, new.manifest_sha256)
        self.assertEqual(BackfillRow.objects.filter(manifest_sha256=old.manifest_sha256).count(), 1)
        self.assertEqual(BackfillRow.objects.filter(manifest_sha256=new.manifest_sha256).count(), 2)

    def test_a_manifest_manifest_already_in_database_for_another_account_is_refused(self) -> None:
        path = self.write_manifest("1,a.pdf,,")
        service = self.make_service()
        service.load_manifest(path, self.account)

        with self.assertRaises(ManifestError) as caught:
            service.load_manifest(path, ServiceAccountFactory())

        self.assertIn("different service account", str(caught.exception))
        self.assertEqual(BackfillRow.objects.count(), 1)

    @parameterized.expand(
        [
            ("not_a_pdf", "1,a.txt,,"),
            ("unsafe_key", "1,../a.pdf,,"),
            ("repeated_key", "1,a.pdf,,\n2,a.pdf,,"),
            ("repeated_sequence", "1,a.pdf,,\n1,b.pdf,,"),
        ]
    )
    def test_a_bad_manifest_loads_nothing(self, _name: str, lines: str) -> None:
        path = self.write_manifest("1,fine.pdf,,", *lines.split("\n"))

        with self.assertRaises(ManifestError):
            self.make_service().load_manifest(path, self.account)

        self.assertEqual(BackfillRow.objects.count(), 0)

    def test_a_missing_file_is_a_plain_error(self) -> None:
        with self.assertRaises(ManifestError) as caught:
            self.make_service().load_manifest(self.folder / "nope.csv", self.account)

        self.assertIn("read the manifest", str(caught.exception))

    def race_with_another_load(self, path: Path, winner: object) -> object:
        """Makes another process's rows appear between our check and our insert."""
        real_bulk_create = BackfillRow.objects.bulk_create

        def bulk_create_after_the_winner(rows: list[BackfillRow], **kwargs: object) -> object:
            BackfillRowFactory(
                manifest_sha256=sha256(path.read_bytes()),
                sequence=1,
                file_source_key="a.pdf",
                service_account=winner,
            )
            return real_bulk_create(rows, **kwargs)

        return patch.object(BackfillRow.objects, "bulk_create", bulk_create_after_the_winner)

    def test_a_load_that_races_another_for_the_same_account_is_not_an_error(self) -> None:
        path = self.write_manifest("1,a.pdf,,")

        with self.race_with_another_load(path, winner=self.account):
            self.make_service().load_manifest(path, self.account)

        self.assertEqual(BackfillRow.objects.count(), 1)

    def test_a_load_that_races_another_for_a_different_account_is_refused(self) -> None:
        path = self.write_manifest("1,a.pdf,,")

        with (
            self.race_with_another_load(path, winner=ServiceAccountFactory()),
            self.assertRaises(ManifestError) as caught,
        ):
            self.make_service().load_manifest(path, self.account)

        self.assertIn("different service account", str(caught.exception))


class FailedRowsTests(BackfillServiceTestCase):
    def test_lists_this_manifests_failed_rows_in_sequence_order(self) -> None:
        for sequence, status in ((3, "failed"), (1, "failed"), (2, "pending")):
            self.make_row(
                f"f{sequence}.pdf", sequence=sequence, manifest_sha256=MANIFEST_ID, status=status
            )
        self.make_row("other.pdf", sequence=1, manifest_sha256="b" * 64, status="failed")

        rows = self.make_service().failed_rows(MANIFEST_ID)

        self.assertEqual([row.sequence for row in rows], [1, 3])


class PreviewTests(BackfillServiceTestCase):
    """`--dry-run`: what the next run would take, with nothing written."""

    def write_manifest(self, *lines: str) -> Path:
        path = self.folder / "manifest.csv"
        path.write_text("".join(f"{line}\n" for line in lines))
        return path

    def test_a_manifest_not_loaded_yet_previews_its_first_files_and_loads_nothing(self) -> None:
        path = self.write_manifest("1,a.pdf,,", "2,b.pdf,,", "3,c.pdf,,")

        preview = self.make_service().preview(path, limit=2, include_failed=False)

        self.assertFalse(preview.manifest_already_in_database)
        self.assertEqual(preview.row_count, 3)
        self.assertEqual(preview.next_files, [(1, "a.pdf"), (2, "b.pdf")])
        self.assertEqual(BackfillRow.objects.count(), 0)

    def test_a_manifest_not_loaded_yet_previews_in_sequence_order_like_a_real_run(self) -> None:
        path = self.write_manifest("5,e.pdf,,", "3,c.pdf,,", "1,a.pdf,,")
        service = self.make_service()

        before = service.preview(path, limit=2, include_failed=False)
        service.load_manifest(path, self.account)
        after = service.preview(path, limit=2, include_failed=False)

        self.assertEqual(before.next_files, [(1, "a.pdf"), (3, "c.pdf")])
        self.assertEqual(after.next_files, before.next_files)

    def test_the_preview_of_an_unloaded_manifest_lists_what_the_real_run_then_takes(self) -> None:
        for number in (4, 2, 3, 1):
            self.write_pdf(f"f{number}.pdf", f"%PDF-1.4 file {number}".encode())
        path = self.write_manifest("4,f4.pdf,,", "2,f2.pdf,,", "3,f3.pdf,,", "1,f1.pdf,,")
        service = self.make_service()

        preview = service.preview(path, limit=3, include_failed=False)
        loaded = service.load_manifest(path, self.account)
        service.run(loaded.manifest_sha256, limit=3)

        done = BackfillRow.objects.filter(status=BackfillRowStatus.DONE).order_by("sequence")
        self.assertEqual(preview.next_files, [(row.sequence, row.file_source_key) for row in done])

    def test_a_loaded_manifest_previews_what_is_left(self) -> None:
        path = self.write_manifest("1,a.pdf,,", "2,b.pdf,,", "3,c.pdf,,")
        service = self.make_service()
        loaded = service.load_manifest(path, self.account)
        BackfillRow.objects.filter(sequence=1).update(status=BackfillRowStatus.FAILED)

        preview = service.preview(path, limit=None, include_failed=False)

        self.assertTrue(preview.manifest_already_in_database)
        self.assertEqual(preview.manifest_sha256, loaded.manifest_sha256)
        self.assertEqual(preview.next_files, [(2, "b.pdf"), (3, "c.pdf")])

    def test_the_preview_of_a_loaded_manifest_can_include_failed_rows(self) -> None:
        path = self.write_manifest("1,a.pdf,,", "2,b.pdf,,")
        service = self.make_service()
        service.load_manifest(path, self.account)
        BackfillRow.objects.filter(sequence=1).update(status=BackfillRowStatus.FAILED)

        preview = service.preview(path, limit=None, include_failed=True)

        self.assertEqual(preview.next_files, [(1, "a.pdf"), (2, "b.pdf")])

    def test_a_bad_manifest_is_refused(self) -> None:
        path = self.write_manifest("0,a.pdf,,")

        with self.assertRaises(ManifestError):
            self.make_service().preview(path, limit=None, include_failed=False)


class NextRowsTests(BackfillServiceTestCase):
    def test_returns_pending_rows_in_sequence_order_up_to_the_limit(self) -> None:
        for number in (3, 1, 2):
            self.make_row(f"f{number}.pdf", sequence=number, manifest_sha256=MANIFEST_ID)

        rows = self.make_service().next_rows(MANIFEST_ID, limit=2)

        self.assertEqual([row.sequence for row in rows], [1, 2])

    def test_no_limit_returns_every_remaining_row(self) -> None:
        self.make_rows(3, write_files=False)

        rows = self.make_service().next_rows(MANIFEST_ID, limit=None)

        self.assertEqual(len(rows), 3)

    def test_skips_done_rows_and_by_default_failed_rows(self) -> None:
        done = self.make_row("d.pdf", sequence=1, manifest_sha256=MANIFEST_ID)
        done.status = BackfillRowStatus.DONE
        done.remediation = RemediationFactory(service_account=self.account)
        done.save()
        self.make_row(
            "f.pdf", sequence=2, manifest_sha256=MANIFEST_ID, status=BackfillRowStatus.FAILED
        )
        self.make_row("p.pdf", sequence=3, manifest_sha256=MANIFEST_ID)

        rows = self.make_service().next_rows(MANIFEST_ID, limit=None)

        self.assertEqual([row.sequence for row in rows], [3])

    def test_include_failed_brings_failed_rows_back_in_order(self) -> None:
        self.make_row(
            "f.pdf", sequence=1, manifest_sha256=MANIFEST_ID, status=BackfillRowStatus.FAILED
        )
        self.make_row("p.pdf", sequence=2, manifest_sha256=MANIFEST_ID)

        rows = self.make_service().next_rows(MANIFEST_ID, limit=None, include_failed=True)

        self.assertEqual([row.sequence for row in rows], [1, 2])

    def test_only_looks_at_the_manifest_asked_for(self) -> None:
        self.make_row("o.pdf", sequence=1, manifest_sha256="b" * 64)

        self.assertEqual(self.make_service().next_rows(MANIFEST_ID, limit=None), [])


class ProcessRowTests(BackfillServiceTestCase):
    def test_returns_the_status_it_gave_the_row(self) -> None:
        self.write_pdf("good.pdf")
        good = self.make_row("good.pdf", sequence=1)
        missing = self.make_row("missing.pdf", sequence=2)
        service = self.make_service()

        self.assertEqual(service.process_row(good), BackfillRowStatus.DONE)
        self.assertEqual(service.process_row(missing), BackfillRowStatus.FAILED)

    def test_a_new_file_is_processed_and_its_row_is_done(self) -> None:
        self.write_pdf("docs/a.pdf", b"%PDF one")
        row = self.make_row("docs/a.pdf")

        self.make_service().process_row(row)

        row.refresh_from_db()
        remediation = Remediation.objects.get()
        self.runner.assert_called_once_with(str(remediation.pk))
        self.assertEqual(row.status, BackfillRowStatus.DONE)
        self.assertEqual(row.remediation, remediation)
        self.assertEqual(row.content_hash, sha256(b"%PDF one"))
        self.assertEqual(row.error, "")
        self.assertEqual(remediation.service_account, self.account)
        self.assertEqual(remediation.original_filename, "a.pdf")

    def test_a_file_already_finished_is_a_dedupe_hit_and_is_not_processed_again(self) -> None:
        self.write_pdf("a.pdf", b"%PDF same")
        self.write_pdf("copy/b.pdf", b"%PDF same")
        first, second = self.make_row("a.pdf"), self.make_row("copy/b.pdf")
        service = self.make_service()

        service.process_row(first)
        service.process_row(second)

        first.refresh_from_db()
        second.refresh_from_db()
        self.runner.assert_called_once()
        self.assertEqual(Remediation.objects.count(), 1)
        self.assertEqual(first.remediation, second.remediation)
        self.assertEqual(second.status, BackfillRowStatus.DONE)

    def test_a_job_left_running_by_a_killed_run_is_finished_not_duplicated(self) -> None:
        self.write_pdf("a.pdf", b"%PDF killed")
        left_behind, _ = RemediationService().get_or_create_from_upload(
            self.account, PdfUploadFactory(name="a.pdf", content=b"%PDF killed")
        )
        Remediation.objects.filter(pk=left_behind.pk).update(status=JobStatus.RUNNING)
        row = self.make_row("a.pdf")

        self.make_service().process_row(row)

        row.refresh_from_db()
        self.runner.assert_called_once_with(str(left_behind.pk))
        self.assertEqual(Remediation.objects.count(), 1)
        self.assertEqual(row.remediation, left_behind)
        self.assertEqual(row.status, BackfillRowStatus.DONE)

    @parameterized.expand(
        [
            ("compliant", JobStatus.COMPLIANT),
            ("noncompliant", JobStatus.NONCOMPLIANT),
            ("error", JobStatus.ERROR),
            ("skipped", JobStatus.SKIPPED),
        ]
    )
    def test_every_finished_result_makes_the_row_done(self, _name: str, status: str) -> None:
        # `noncompliant` and `error` are results, not failures to run (ADR 0046).
        self.write_pdf("a.pdf")
        row = self.make_row("a.pdf")

        self.make_service(runner=self.pipeline_finishing_as(status)).process_row(row)

        row.refresh_from_db()
        self.assertEqual(row.status, BackfillRowStatus.DONE)
        self.assertEqual(row.remediation.status, status)

    def test_an_unreadable_file_fails_the_row_with_a_short_reason(self) -> None:
        row = self.make_row("missing.pdf")

        self.make_service().process_row(row)

        row.refresh_from_db()
        self.assertEqual(row.status, BackfillRowStatus.FAILED)
        self.assertEqual(row.error, "File not found in the source folder.")
        self.runner.assert_not_called()
        self.assertEqual(Remediation.objects.count(), 0)

    def test_an_unexpected_error_fails_the_row_without_storing_its_text(self) -> None:
        self.write_pdf("a.pdf")
        row = self.make_row("a.pdf")
        runner = MagicMock(side_effect=ValueError("secret /home/maria/file"))

        with self.assertLogs("backfill.services.backfill_service", level="ERROR"):
            self.make_service(runner=runner).process_row(row)

        row.refresh_from_db()
        self.assertEqual(row.status, BackfillRowStatus.FAILED)
        self.assertEqual(row.error, "Unexpected error (ValueError). See the log.")
        self.assertNotIn("secret", row.error)

    def test_a_pipeline_that_returns_without_finishing_fails_the_row(self) -> None:
        self.write_pdf("a.pdf")
        row = self.make_row("a.pdf")

        self.make_service(runner=MagicMock()).process_row(row)

        row.refresh_from_db()
        self.assertEqual(row.status, BackfillRowStatus.FAILED)
        self.assertEqual(row.error, "The pipeline did not finish this file.")
        self.assertIsNone(row.remediation)

    def test_a_file_that_differs_from_the_manifest_hash_is_refused_before_anything_is_made(
        self,
    ) -> None:
        self.write_pdf("a.pdf", b"%PDF changed since the manifest")
        row = self.make_row("a.pdf", content_hash=sha256(b"%PDF what the manifest saw"))

        self.make_service().process_row(row)

        row.refresh_from_db()
        self.assertEqual(row.status, BackfillRowStatus.FAILED)
        self.assertEqual(row.error, "The file does not match the hash in the manifest.")
        self.runner.assert_not_called()
        self.assertEqual(Remediation.objects.count(), 0)

    def test_a_file_that_matches_the_manifest_hash_is_processed(self) -> None:
        self.write_pdf("a.pdf", b"%PDF as expected")
        row = self.make_row("a.pdf", content_hash=sha256(b"%PDF as expected"))

        self.make_service().process_row(row)

        row.refresh_from_db()
        self.assertEqual(row.status, BackfillRowStatus.DONE)

    def test_the_row_records_the_hash_the_stored_job_has_not_a_second_read_of_the_file(
        self,
    ) -> None:
        # If the file changed between our read and the one inside `get_or_create_from_upload`,
        # the row must still agree with the job that was actually stored.
        self.write_pdf("a.pdf", b"%PDF first read")
        stored = RemediationFactory(
            service_account=self.account, status=JobStatus.COMPLIANT, content_hash="d" * 64
        )
        remediations = create_autospec(RemediationService, instance=True)
        remediations.get_or_create_from_upload.return_value = (stored, False)
        row = self.make_row("a.pdf")
        service = BackfillService(
            FolderAdapter(self.folder), remediation_service=remediations, run_pipeline=self.runner
        )

        service.process_row(row)

        row.refresh_from_db()
        self.assertEqual((row.status, row.content_hash), (BackfillRowStatus.DONE, "d" * 64))

    def test_a_manifest_hash_that_the_stored_job_does_not_have_fails_the_row(self) -> None:
        self.write_pdf("a.pdf", b"%PDF first read")
        stored = RemediationFactory(
            service_account=self.account, status=JobStatus.COMPLIANT, content_hash="d" * 64
        )
        remediations = create_autospec(RemediationService, instance=True)
        remediations.get_or_create_from_upload.return_value = (stored, False)
        row = self.make_row("a.pdf", content_hash=sha256(b"%PDF first read"))
        service = BackfillService(
            FolderAdapter(self.folder), remediation_service=remediations, run_pipeline=self.runner
        )

        service.process_row(row)

        row.refresh_from_db()
        self.assertEqual((row.status, row.error), (BackfillRowStatus.FAILED, HASH_MISMATCH_REASON))

    def test_a_failed_row_that_works_on_retry_loses_its_old_error(self) -> None:
        self.write_pdf("a.pdf")
        row = self.make_row("a.pdf", status=BackfillRowStatus.FAILED, error="earlier problem")

        self.make_service().process_row(row)

        row.refresh_from_db()
        self.assertEqual((row.status, row.error), (BackfillRowStatus.DONE, ""))

    def test_the_file_is_closed_after_a_success(self) -> None:
        reader = TrackingReader(b"%PDF one")

        self.make_service(reader=reader).process_row(self.make_row("a.pdf"))

        self.assertTrue(reader.handle.closed)

    def test_the_file_is_closed_after_a_pipeline_error(self) -> None:
        reader = TrackingReader(b"%PDF one")
        runner = MagicMock(side_effect=ValueError("boom"))

        with self.assertLogs("backfill.services.backfill_service", level="ERROR"):
            self.make_service(reader=reader, runner=runner).process_row(self.make_row("a.pdf"))

        self.assertTrue(reader.handle.closed)

    def test_ctrl_c_is_not_swallowed_and_leaves_the_row_pending(self) -> None:
        self.write_pdf("a.pdf")
        row = self.make_row("a.pdf")

        with self.assertRaises(KeyboardInterrupt):
            self.make_service(runner=MagicMock(side_effect=KeyboardInterrupt)).process_row(row)

        row.refresh_from_db()
        self.assertEqual(row.status, BackfillRowStatus.PENDING)


class MarkTests(BackfillServiceTestCase):
    def finished_remediation(self, account: object = None, status: str = JobStatus.COMPLIANT):
        return RemediationFactory(service_account=account or self.account, status=status)

    def test_mark_done_sets_status_and_result_together(self) -> None:
        row = self.make_row()
        remediation = self.finished_remediation()

        self.make_service().mark_done(row, remediation)

        row.refresh_from_db()
        self.assertEqual(
            (row.status, row.remediation, row.content_hash, row.error),
            (BackfillRowStatus.DONE, remediation, remediation.content_hash, ""),
        )

    @parameterized.expand(
        [
            ("another_accounts_result", "other_account", JobStatus.COMPLIANT),
            ("an_unfinished_result", "same_account", JobStatus.RUNNING),
        ]
    )
    def test_mark_done_refuses_a_result_that_is_not_this_rows(
        self, _name: str, whose: str, status: str
    ) -> None:
        row = self.make_row()
        account = ServiceAccountFactory() if whose == "other_account" else self.account
        remediation = self.finished_remediation(account, status)

        with self.assertRaises(ValueError):
            self.make_service().mark_done(row, remediation)

        row.refresh_from_db()
        self.assertEqual(row.status, BackfillRowStatus.PENDING)

    def test_mark_failed_records_the_reason(self) -> None:
        row = self.make_row()

        self.make_service().mark_failed(row, "File not found in the source folder.")

        row.refresh_from_db()
        self.assertEqual(
            (row.status, row.error),
            (BackfillRowStatus.FAILED, "File not found in the source folder."),
        )


class RunTests(BackfillServiceTestCase):
    def test_a_run_is_refused_while_the_task_queue_has_work_and_touches_nothing(self) -> None:
        self.make_rows(2)
        queue = create_autospec(TaskQueueService, instance=True)
        queue.has_ready_tasks.return_value = True
        service = BackfillService(
            FolderAdapter(self.folder), run_pipeline=self.runner, task_queue=queue
        )

        with self.assertRaises(WorkerBusy) as caught:
            service.run(MANIFEST_ID, limit=None)

        self.assertIn("Stop the worker", str(caught.exception))

        self.runner.assert_not_called()
        self.assertEqual(set(self.statuses().values()), {BackfillRowStatus.PENDING})
        self.assertIsNone(advisory_lock_holder_pid())

    def test_a_run_goes_ahead_when_the_task_queue_is_empty(self) -> None:
        self.make_rows(1)
        queue = create_autospec(TaskQueueService, instance=True)
        queue.has_ready_tasks.return_value = False
        service = BackfillService(
            FolderAdapter(self.folder), run_pipeline=self.runner, task_queue=queue
        )

        self.assertEqual(service.run(MANIFEST_ID, limit=None).done, 1)

    @override_settings(TASKS={"default": {"BACKEND": "django_tasks_db.DatabaseBackend"}})
    def test_by_default_a_task_waiting_in_the_real_queue_refuses_the_run(self) -> None:
        self.make_rows(1)
        process_remediation.enqueue("00000000-0000-0000-0000-000000000000")

        with self.assertRaises(WorkerBusy):
            self.make_service().run(MANIFEST_ID, limit=None)

    def test_each_run_takes_the_next_rows_and_the_next_run_starts_where_it_stopped(self) -> None:
        self.make_rows(5)
        service = self.make_service()

        first = service.run(MANIFEST_ID, limit=2)
        after_first = self.statuses()
        second = service.run(MANIFEST_ID, limit=2)

        self.assertEqual((first.processed, first.stopped_because), (2, StopReason.LIMIT))
        self.assertEqual(
            after_first,
            {
                1: BackfillRowStatus.DONE,
                2: BackfillRowStatus.DONE,
                3: BackfillRowStatus.PENDING,
                4: BackfillRowStatus.PENDING,
                5: BackfillRowStatus.PENDING,
            },
        )
        self.assertEqual(second.processed, 2)
        self.assertEqual(self.statuses()[3], BackfillRowStatus.DONE)
        self.assertEqual(self.statuses()[5], BackfillRowStatus.PENDING)

    def test_files_are_processed_in_sequence_order(self) -> None:
        self.make_rows(3)

        self.make_service().run(MANIFEST_ID, limit=None)

        called_for = [
            Remediation.objects.get(pk=call.args[0]).original_filename
            for call in self.runner.call_args_list
        ]
        self.assertEqual(called_for, ["file-1.pdf", "file-2.pdf", "file-3.pdf"])

    def test_running_out_of_rows_says_so(self) -> None:
        self.make_rows(2)

        result = self.make_service().run(MANIFEST_ID, limit=10)

        self.assertEqual((result.processed, result.stopped_because), (2, StopReason.NOTHING_LEFT))

    def test_a_failed_file_does_not_stop_the_run(self) -> None:
        self.make_rows(3)
        (self.folder / "file-2.pdf").unlink()

        result = self.make_service().run(MANIFEST_ID, limit=None)

        self.assertEqual((result.done, result.failed), (2, 1))
        self.assertEqual(
            self.statuses(),
            {
                1: BackfillRowStatus.DONE,
                2: BackfillRowStatus.FAILED,
                3: BackfillRowStatus.DONE,
            },
        )

    def test_failed_rows_are_skipped_unless_asked_for(self) -> None:
        self.make_rows(2)
        (self.folder / "file-1.pdf").unlink()
        service = self.make_service()
        service.run(MANIFEST_ID, limit=None)
        self.write_pdf("file-1.pdf", b"%PDF back again")

        skipped = service.run(MANIFEST_ID, limit=None)
        retried = service.run(MANIFEST_ID, limit=None, include_failed=True)

        self.assertEqual(skipped.processed, 0)
        self.assertEqual((retried.done, retried.failed), (1, 0))
        self.assertEqual(self.statuses()[1], BackfillRowStatus.DONE)

    def test_a_stop_time_that_has_already_passed_does_nothing(self) -> None:
        self.make_rows(2)
        now = timezone.now()
        service = self.make_service(now=lambda: now)

        result = service.run(MANIFEST_ID, limit=None, stop_at=now - timedelta(minutes=1))

        self.assertEqual((result.processed, result.stopped_because), (0, StopReason.STOP_AT))
        self.runner.assert_not_called()

    def test_the_stop_time_passing_mid_run_finishes_the_current_file_then_stops(self) -> None:
        self.make_rows(3)
        stop_at = timezone.now()
        # Asked once before each file: before the first it is early, before the second it is late.
        clock = MagicMock(side_effect=[stop_at - timedelta(seconds=1), stop_at])
        service = self.make_service(now=clock)

        result = service.run(MANIFEST_ID, limit=None, stop_at=stop_at)

        self.assertEqual((result.processed, result.stopped_because), (1, StopReason.STOP_AT))
        self.assertEqual(self.statuses()[1], BackfillRowStatus.DONE)
        self.assertEqual(self.statuses()[2], BackfillRowStatus.PENDING)

    def test_without_a_stop_time_the_clock_is_not_asked(self) -> None:
        self.make_rows(1)
        clock = MagicMock()

        self.make_service(now=clock).run(MANIFEST_ID, limit=None)

        clock.assert_not_called()

    def test_a_second_run_at_the_same_time_is_refused_and_touches_nothing(self) -> None:
        self.make_rows(2)

        with BackfillLock(), self.assertRaises(BackfillLocked):
            self.make_service().run(MANIFEST_ID, limit=None)

        self.runner.assert_not_called()
        self.assertEqual(set(self.statuses().values()), {BackfillRowStatus.PENDING})

    def test_before_first_file_runs_once_with_the_lock_held_and_before_any_file(self) -> None:
        self.make_rows(2)
        seen: list[object] = []

        def before_first_file() -> None:
            seen.append((advisory_lock_holder_pid(), self.runner.call_count))

        self.make_service().run(MANIFEST_ID, limit=None, before_first_file=before_first_file)

        self.assertEqual(len(seen), 1)
        lock_holder, files_run_so_far = seen[0]
        self.assertIsNotNone(lock_holder)
        self.assertEqual(files_run_so_far, 0)

    def test_before_first_file_is_not_called_when_there_is_nothing_to_do(self) -> None:
        before_first_file = MagicMock()

        self.make_service().run(MANIFEST_ID, limit=None, before_first_file=before_first_file)

        before_first_file.assert_not_called()

    def test_a_refused_run_never_calls_before_first_file(self) -> None:
        self.make_rows(2)
        before_first_file = MagicMock()

        with BackfillLock(), self.assertRaises(BackfillLocked):
            self.make_service().run(MANIFEST_ID, limit=None, before_first_file=before_first_file)

        before_first_file.assert_not_called()

    def test_a_busy_worker_never_calls_before_first_file(self) -> None:
        self.make_rows(2)
        queue = create_autospec(TaskQueueService, instance=True)
        queue.has_ready_tasks.return_value = True
        service = BackfillService(
            FolderAdapter(self.folder), run_pipeline=self.runner, task_queue=queue
        )
        before_first_file = MagicMock()

        with self.assertRaises(WorkerBusy):
            service.run(MANIFEST_ID, limit=None, before_first_file=before_first_file)

        before_first_file.assert_not_called()

    def test_if_before_first_file_raises_nothing_runs_and_the_lock_is_released(self) -> None:
        self.make_rows(2)

        with self.assertRaisesMessage(RuntimeError, "OCR is down"):
            self.make_service().run(
                MANIFEST_ID,
                limit=None,
                before_first_file=MagicMock(side_effect=RuntimeError("OCR is down")),
            )

        self.runner.assert_not_called()
        self.assertEqual(set(self.statuses().values()), {BackfillRowStatus.PENDING})
        self.assertIsNone(advisory_lock_holder_pid())

    def test_the_lock_is_free_again_after_a_run(self) -> None:
        self.make_rows(1)

        self.make_service().run(MANIFEST_ID, limit=None)

        with BackfillLock():
            pass

    def test_the_lock_is_free_again_after_ctrl_c_and_the_row_stays_pending(self) -> None:
        self.make_rows(2)
        service = self.make_service(runner=MagicMock(side_effect=KeyboardInterrupt))

        with self.assertRaises(KeyboardInterrupt):
            service.run(MANIFEST_ID, limit=None)

        self.assertEqual(set(self.statuses().values()), {BackfillRowStatus.PENDING})
        with BackfillLock():
            pass

    def test_the_lock_is_held_during_the_pipeline_but_not_by_the_default_connection(self) -> None:
        self.make_rows(1)
        seen: dict[str, int | None] = {}

        def spy(remediation_id: str) -> None:
            seen["holder"] = advisory_lock_holder_pid()
            seen["default"] = connection.connection.info.backend_pid
            self.pipeline_finishing_as(JobStatus.COMPLIANT)(remediation_id)

        self.make_service(runner=spy).run(MANIFEST_ID, limit=None)

        self.assertIsNotNone(seen["holder"])
        self.assertNotEqual(seen["holder"], seen["default"])

    def test_losing_the_lock_stops_the_run_before_the_next_file(self) -> None:
        self.make_rows(3)

        def kill_the_lock_session(remediation_id: str) -> None:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_terminate_backend(%s)", [advisory_lock_holder_pid()])
            self.pipeline_finishing_as(JobStatus.COMPLIANT)(remediation_id)

        service = self.make_service(runner=kill_the_lock_session)

        with self.assertRaises(BackfillLockLost):
            service.run(MANIFEST_ID, limit=None)

        self.assertEqual(self.statuses()[1], BackfillRowStatus.DONE)
        self.assertEqual(self.statuses()[2], BackfillRowStatus.PENDING)

    def test_only_the_manifest_asked_for_is_run(self) -> None:
        self.make_rows(1)
        self.make_row("other.pdf", sequence=1, manifest_sha256="b" * 64)

        self.make_service().run(MANIFEST_ID, limit=None)

        other = BackfillRow.objects.get(manifest_sha256="b" * 64)
        self.assertEqual(other.status, BackfillRowStatus.PENDING)


class SummaryTests(BackfillServiceTestCase):
    def test_counts_left_done_failed_and_the_unhappy_results(self) -> None:
        self.make_rows(5)
        (self.folder / "file-5.pdf").unlink()
        service = self.make_service()
        service.run(MANIFEST_ID, limit=3)
        Remediation.objects.filter(pk=BackfillRow.objects.get(sequence=2).remediation_id).update(
            status=JobStatus.NONCOMPLIANT
        )
        Remediation.objects.filter(pk=BackfillRow.objects.get(sequence=3).remediation_id).update(
            status=JobStatus.ERROR
        )
        service.run(MANIFEST_ID, limit=None)

        summary = service.summary(MANIFEST_ID)

        self.assertEqual(
            (summary.done, summary.failed, summary.left, summary.noncompliant, summary.errored),
            (4, 1, 0, 1, 1),
        )

    def test_failed_rows_are_not_counted_as_left(self) -> None:
        self.make_row(
            "f.pdf", sequence=1, manifest_sha256=MANIFEST_ID, status=BackfillRowStatus.FAILED
        )
        self.make_row("p.pdf", sequence=2, manifest_sha256=MANIFEST_ID)

        summary = self.make_service().summary(MANIFEST_ID)

        self.assertEqual((summary.failed, summary.left), (1, 1))

    def test_an_unknown_manifest_is_all_zeros(self) -> None:
        summary = self.make_service().summary("f" * 64)

        self.assertEqual((summary.done, summary.failed, summary.left), (0, 0, 0))

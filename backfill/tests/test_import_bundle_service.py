import dataclasses
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import create_autospec, patch

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, Storage, default_storage
from django.db import OperationalError, connections, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from backfill.bundle.layout import EntryKey, FileRole
from backfill.bundle.types import (
    ImportedArtifact,
    ImportedContentCheck,
    ImportedRemediation,
    ImportedVerificationResult,
)
from backfill.bundle.validator import BundleValidator
from backfill.import_errors import ImportConflict, ImportRefused
from backfill.lock import BackfillLock, BackfillLocked, BackfillLockLost
from backfill.services.import_bundle_service import ImportBundleService
from backfill.services.types import ImportReport, SkipReason
from backfill.tests.helpers import BundleBuilder, use_temporary_storage
from remediation.build_storage_paths import build_original_path
from remediation.models import (
    Remediation,
    RemediationArtifact,
    RemediationContentCheck,
    RemediationSource,
    VerificationResult,
)
from remediation.services.remediation_service import RemediationService
from remediation.tests.factories import PdfUploadFactory, RemediationFactory

PIPELINE = settings.PIPELINE_VERSION
DOCUMENT_CREATED_AT = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)


class HookedStorage(FileSystemStorage):
    """A folder storage that calls `on_save` with each file's name right after writing it, so a
    test can make something happen in the middle of an import."""

    def __init__(self, on_save: Callable[[str], None]) -> None:
        super().__init__(location=default_storage.location)  # type: ignore[attr-defined]
        self.on_save = on_save

    def _save(self, name: str, content: Any) -> str:
        saved = super()._save(name, content)
        self.on_save(saved)
        return saved


class ImportBundleServiceTestCase(TestCase):
    """Shared set-up: an account, a temporary storage, and a way to run an import."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.account = ServiceAccountFactory()

    def setUp(self) -> None:
        use_temporary_storage(self)

    def builder(self) -> BundleBuilder:
        return BundleBuilder(self.account, pipeline=PIPELINE)

    def run_import(
        self, builder: BundleBuilder, service: ImportBundleService | None = None, **options: Any
    ) -> ImportReport:
        return (service or ImportBundleService()).import_bundle(
            builder.build(), self.account, **options
        )

    def final_path(self, entry: dict[str, Any]) -> str:
        return (
            f"remediations/{self.account.id}/{entry['content_hash']}/{entry['id']}/imported/"
            f"{entry['original_filename']}"
        )

    def original_path(self, entry: dict[str, Any]) -> str:
        return build_original_path(
            self.account.id, entry["content_hash"], entry["original_filename"]
        )

    def read(self, path: str) -> bytes:
        with default_storage.open(path, "rb") as stored:
            return stored.read()


class ImportBundleServiceTests(ImportBundleServiceTestCase):
    def test_imports_each_document_with_its_rows_and_files(self) -> None:
        builder = self.builder()
        with_results = builder.add_document(
            original=b"%PDF one",
            final=b"%PDF one fixed",
            verification_results=[
                {
                    "step": "postcheck",
                    "is_compliant": False,
                    "verapdf_version": "1.28.1",
                    "failed_rules": [{"severity": "major"}],
                    "created_at": "2026-12-01T10:02:00Z",
                }
            ],
            content_check={
                "manual_review_items": ["alt text"],
                "created_at": "2026-12-01T10:02:30Z",
            },
        )
        plain = builder.add_document(original=b"%PDF two", final=b"%PDF two fixed")

        report = self.run_import(builder)

        self.assertEqual((report.imported, report.skipped, report.replans), (2, [], 0))
        row = Remediation.objects.get(pk=with_results["id"])
        self.assertEqual(row.service_account, self.account)
        self.assertEqual(row.source, RemediationSource.BULK_IMPORT)
        self.assertEqual(row.status, Remediation.JobStatus.COMPLIANT)
        self.assertEqual(row.pipeline_version, PIPELINE)
        self.assertEqual(row.source_pdf_uri, self.original_path(with_results))
        self.assertEqual(row.final_output_uri, self.final_path(with_results))
        self.assertEqual(self.read(row.source_pdf_uri), b"%PDF one")
        self.assertEqual(self.read(row.final_output_uri), b"%PDF one fixed")
        self.assertEqual(self.read(self.final_path(plain)), b"%PDF two fixed")
        self.assertEqual(RemediationArtifact.objects.filter(remediation=row).count(), 1)
        self.assertEqual(
            list(
                VerificationResult.objects.filter(remediation=row).values_list(
                    "failed_rules", flat=True
                )
            ),
            [[{"severity": "major"}]],
        )
        self.assertEqual(
            RemediationContentCheck.objects.get(remediation=row).manual_review_items, ["alt text"]
        )
        self.assertFalse(
            RemediationContentCheck.objects.filter(remediation_id=plain["id"]).exists()
        )

    def test_a_later_submit_of_the_same_file_gets_the_imported_result_and_queues_nothing(
        self,
    ) -> None:
        builder = self.builder()
        entry = builder.add_document(original=b"%PDF the same file")
        self.run_import(builder)
        service = RemediationService()

        found, created = service.get_or_create_from_upload(
            self.account, PdfUploadFactory(name="document.pdf", content=b"%PDF the same file")
        )

        self.assertEqual(str(found.id), entry["id"])
        self.assertFalse(created)
        self.assertFalse(service.claim_enqueue(found, created))
        self.assertEqual(Remediation.objects.count(), 1)

    def test_importing_the_same_bundle_again_skips_everything(self) -> None:
        builder = self.builder()
        builder.add_document()
        builder.add_document()
        self.run_import(builder)

        report = self.run_import(builder)

        self.assertEqual(report.imported, 0)
        self.assertEqual(len(report.skipped), 2)
        self.assertEqual({skip.reason for skip in report.skipped}, {SkipReason.HAS_RESULT})
        self.assertEqual(Remediation.objects.count(), 2)

    def test_a_newer_finished_result_is_not_overwritten(self) -> None:
        builder = self.builder()
        entry = builder.add_document(original=b"%PDF kept")
        newer = RemediationFactory(
            service_account=self.account,
            content_hash=entry["content_hash"],
            status=Remediation.JobStatus.NONCOMPLIANT,
        )

        report = self.run_import(builder)

        self.assertEqual(report.imported, 0)
        self.assertEqual(report.skipped[0].reason, SkipReason.HAS_RESULT)
        self.assertEqual(report.skipped[0].content_hash, entry["content_hash"])
        self.assertEqual(list(Remediation.objects.all()), [newer])
        self.assertFalse(default_storage.exists(self.final_path(entry)))

    @parameterized.expand(
        [
            ("queued", Remediation.JobStatus.QUEUED),
            ("running", Remediation.JobStatus.RUNNING),
        ]
    )
    def test_a_document_still_queued_or_running_is_skipped(self, _name: str, status: str) -> None:
        builder = self.builder()
        entry = builder.add_document()
        busy = RemediationFactory(
            service_account=self.account, content_hash=entry["content_hash"], status=status
        )

        report = self.run_import(builder)

        self.assertEqual(report.skipped[0].reason, SkipReason.IN_PROGRESS)
        self.assertEqual(list(Remediation.objects.all()), [busy])

    def test_only_the_documents_without_an_attempt_are_imported(self) -> None:
        builder = self.builder()
        taken = builder.add_document()
        free = builder.add_document()
        RemediationFactory(service_account=self.account, content_hash=taken["content_hash"])

        report = self.run_import(builder)

        self.assertEqual(report.imported, 1)
        self.assertTrue(Remediation.objects.filter(pk=free["id"]).exists())
        self.assertFalse(Remediation.objects.filter(pk=taken["id"]).exists())

    @parameterized.expand(
        [
            ("another_account", "account"),
            ("another_file", "hash"),
        ]
    )
    def test_an_id_that_exists_elsewhere_refuses_the_whole_bundle_before_any_write(
        self, _name: str, kind: str
    ) -> None:
        builder = self.builder()
        fine = builder.add_document()
        clash = builder.add_document()
        RemediationFactory(
            id=clash["id"],
            service_account=ServiceAccountFactory() if kind == "account" else self.account,
            content_hash="f" * 64 if kind == "hash" else clash["content_hash"],
            status=Remediation.JobStatus.COMPLIANT,
        )

        with self.assertRaises(ImportRefused) as refused:
            self.run_import(builder)

        self.assertIn(clash["id"], str(refused.exception))
        self.assertEqual(Remediation.objects.count(), 1)
        for entry in (fine, clash):
            self.assertFalse(default_storage.exists(self.original_path(entry)))
            self.assertFalse(default_storage.exists(self.final_path(entry)))

    def test_a_failure_at_insert_leaves_no_rows_and_no_finals_but_keeps_originals(self) -> None:
        builder = self.builder()
        entry = builder.add_document()

        with (
            patch.object(
                RemediationArtifact.objects, "bulk_create", autospec=True, side_effect=RuntimeError
            ),
            self.assertRaises(RuntimeError),
        ):
            self.run_import(builder)

        self.assertEqual(Remediation.objects.count(), 0)
        self.assertFalse(default_storage.exists(self.final_path(entry)))
        self.assertTrue(default_storage.exists(self.original_path(entry)))

    def test_a_failure_that_may_have_committed_keeps_the_finals(self) -> None:
        builder = self.builder()
        entry = builder.add_document()
        real_atomic = transaction.atomic

        @contextmanager
        def commit_then_lose_the_connection() -> Iterator[None]:
            with real_atomic():
                yield
            raise OperationalError("the connection dropped as the commit finished")

        def atomic(*args: Any, **kwargs: Any) -> Any:
            # Django's own bulk calls pass `using=`; the import's transaction passes nothing.
            if args or kwargs:
                return real_atomic(*args, **kwargs)
            return commit_then_lose_the_connection()

        with (
            patch(
                "backfill.services.import_bundle_service.transaction.atomic",
                side_effect=atomic,
            ),
            self.assertRaises(OperationalError),
        ):
            self.run_import(builder)

        self.assertTrue(Remediation.objects.filter(pk=entry["id"]).exists())
        self.assertTrue(default_storage.exists(self.final_path(entry)))

    def test_a_change_between_the_plan_and_the_commit_stops_the_import(self) -> None:
        builder = self.builder()
        entry = builder.add_document()

        def someone_submits(saved: str) -> None:
            if "/imported/" in saved:
                RemediationFactory(
                    service_account=self.account,
                    content_hash=entry["content_hash"],
                    status=Remediation.JobStatus.QUEUED,
                )

        with self.assertRaises(ImportConflict):
            self.run_import(builder, ImportBundleService(storage=HookedStorage(someone_submits)))

        self.assertEqual(Remediation.objects.count(), 1)
        self.assertEqual(Remediation.objects.get().source, RemediationSource.API)
        self.assertFalse(default_storage.exists(self.final_path(entry)))
        self.assertTrue(default_storage.exists(self.original_path(entry)))

    def test_with_replan_a_changed_document_is_skipped_and_the_rest_imported(self) -> None:
        builder = self.builder()
        first = builder.add_document()
        second = builder.add_document()
        fired: list[str] = []

        def someone_submits_once(saved: str) -> None:
            if "/imported/" in saved and not fired:
                fired.append(saved)
                RemediationFactory(
                    service_account=self.account,
                    content_hash=first["content_hash"],
                    status=Remediation.JobStatus.QUEUED,
                )

        report = self.run_import(
            builder,
            ImportBundleService(storage=HookedStorage(someone_submits_once)),
            replan_if_changed=True,
        )

        self.assertEqual((report.imported, report.replans), (1, 1))
        self.assertEqual(report.skipped[0].reason, SkipReason.IN_PROGRESS)
        self.assertTrue(Remediation.objects.filter(pk=second["id"]).exists())
        self.assertFalse(Remediation.objects.filter(pk=first["id"]).exists())
        self.assertFalse(default_storage.exists(self.final_path(first)))

    def test_with_replan_it_gives_up_after_three_replans_and_changes_nothing(self) -> None:
        builder = self.builder()
        entries = [builder.add_document() for _ in range(5)]
        hashes = {entry["content_hash"] for entry in entries}
        handled: set[str] = set()

        def someone_submits_each_time(saved: str) -> None:
            # Once per pass: when the last document's final is written. That document is never
            # the one submitted, so it is in every plan.
            if saved != self.final_path(entries[-1]):
                return
            fresh = next(entry for entry in entries if entry["content_hash"] not in handled)
            handled.add(fresh["content_hash"])
            RemediationFactory(
                service_account=self.account,
                content_hash=fresh["content_hash"],
                status=Remediation.JobStatus.QUEUED,
            )

        with self.assertRaises(ImportConflict):
            self.run_import(
                builder,
                ImportBundleService(storage=HookedStorage(someone_submits_each_time)),
                replan_if_changed=True,
            )

        # One try and three replans: four conflicts, one made by the test each time.
        self.assertEqual(Remediation.objects.count(), 4)
        self.assertTrue(set(Remediation.objects.values_list("content_hash", flat=True)) <= hashes)
        self.assertEqual(
            Remediation.objects.filter(source=RemediationSource.BULK_IMPORT).count(), 0
        )
        for entry in entries:
            self.assertFalse(default_storage.exists(self.final_path(entry)))

    def test_a_final_left_by_a_crashed_run_is_rewritten_at_the_same_path(self) -> None:
        builder = self.builder()
        entry = builder.add_document(final=b"%PDF proper final")
        default_storage.save(self.final_path(entry), ContentFile(b"%PDF half written"))

        self.run_import(builder)

        row = Remediation.objects.get(pk=entry["id"])
        self.assertEqual(row.final_output_uri, self.final_path(entry))
        self.assertEqual(self.read(row.final_output_uri), b"%PDF proper final")

    def test_an_original_that_is_already_stored_is_left_alone(self) -> None:
        builder = self.builder()
        entry = builder.add_document(original=b"%PDF new copy")
        default_storage.save(self.original_path(entry), ContentFile(b"%PDF a normal submit's"))

        self.run_import(builder)

        self.assertEqual(self.read(self.original_path(entry)), b"%PDF a normal submit's")

    def test_the_bundles_dates_are_kept_so_the_account_is_not_throttled(self) -> None:
        builder = self.builder()
        entry = builder.add_document()
        self.run_import(builder)

        row = Remediation.objects.get(pk=entry["id"])
        artifact = RemediationArtifact.objects.get(remediation=row)

        self.assertEqual(row.created_at, DOCUMENT_CREATED_AT)
        self.assertEqual(artifact.created_at, datetime(2026, 12, 1, 10, 0, 6, tzinfo=UTC))
        usage = RemediationService().recent_submissions(self.account, 24 * 3600)
        self.assertEqual(usage.count, 0)

    @parameterized.expand([("original", FileRole.ORIGINAL, False), ("final", FileRole.FINAL, True)])
    def test_a_pdf_changed_after_the_checks_is_refused_and_never_stored(
        self, _name: str, role: FileRole, original_is_stored: bool
    ) -> None:
        builder = self.builder()
        entry = builder.add_document()
        checked = BundleValidator().validate(builder.build(), self.account)
        path = entry[EntryKey.FILES][role]["path"]
        builder.members[path] = builder.members[path][:-1] + b"X"
        validator = create_autospec(BundleValidator, instance=True)
        validator.validate.return_value = checked

        with self.assertRaises(ImportRefused):
            self.run_import(builder, ImportBundleService(validator=validator))

        self.assertEqual(Remediation.objects.count(), 0)
        self.assertFalse(default_storage.exists(self.final_path(entry)))
        # An unchanged original is a good file at a shared path, so it stays.
        self.assertEqual(default_storage.exists(self.original_path(entry)), original_is_stored)

    def test_a_final_identical_to_the_original_points_at_the_original(self) -> None:
        builder = self.builder()
        entry = builder.add_document(original=b"%PDF already fine", final=b"%PDF already fine")

        self.run_import(builder)

        row = Remediation.objects.get(pk=entry["id"])
        self.assertEqual(row.final_output_uri, row.source_pdf_uri)
        self.assertFalse(default_storage.exists(self.final_path(entry)))

    def test_a_result_with_no_final_pdf_has_no_final_uri(self) -> None:
        builder = self.builder()
        entry = builder.add_document(
            final=None, status=Remediation.JobStatus.ERROR, error="the tool crashed"
        )

        self.run_import(builder)

        row = Remediation.objects.get(pk=entry["id"])
        self.assertEqual((row.status, row.final_output_uri), ("error", ""))

    def test_a_file_name_with_look_alike_characters_is_never_printed_raw(self) -> None:
        # U+202E reverses how a terminal shows the text after it. It is a "format" character,
        # which the manifest's file-name check lets through.
        builder = self.builder()
        builder.add_document(original_filename="a\u202egnp.pdf")
        renamed = create_autospec(Storage, instance=True)
        renamed.exists.return_value = False
        renamed.save.return_value = "some/other/name.pdf"

        with self.assertRaises(ImportRefused) as refused:
            self.run_import(builder, ImportBundleService(storage=renamed))

        self.assertNotIn("\u202e", str(refused.exception))

    def test_a_failed_clean_up_logs_the_path_without_look_alike_characters(self) -> None:
        builder = self.builder()
        builder.add_document(original_filename="a\u202egnp.pdf")
        storage = HookedStorage(lambda saved: None)

        with (
            patch.object(storage, "delete", side_effect=OSError("denied")),
            patch.object(
                RemediationArtifact.objects, "bulk_create", autospec=True, side_effect=RuntimeError
            ),
            self.assertLogs("backfill.adapters.pdf_storage_writer", level="WARNING") as logged,
            self.assertRaises(RuntimeError),
        ):
            self.run_import(builder, ImportBundleService(storage=storage))

        self.assertNotIn("\u202e", "\n".join(logged.output))

    def test_it_refuses_to_run_while_another_backfill_run_holds_the_lock(self) -> None:
        builder = self.builder()
        builder.add_document()

        with BackfillLock(), self.assertRaises(BackfillLocked):
            self.run_import(builder)

        self.assertEqual(Remediation.objects.count(), 0)

    def test_a_lost_lock_keeps_the_files_because_another_run_may_be_using_them(self) -> None:
        class LockLostBeforeTheCommit(BackfillLock):
            checks = 0

            def assert_held(self) -> None:
                self.checks += 1
                if self.checks == 2:  # after the one document's PDFs, before the commit
                    raise BackfillLockLost("The lock was lost.")

        builder = self.builder()
        entry = builder.add_document()

        with self.assertRaises(BackfillLockLost):
            self.run_import(builder, ImportBundleService(lock_factory=LockLostBeforeTheCommit))

        self.assertEqual(Remediation.objects.count(), 0)
        self.assertTrue(default_storage.exists(self.final_path(entry)))

    def test_it_locks_the_accounts_row_the_way_a_submit_does(self) -> None:
        builder = self.builder()
        builder.add_document()
        remediations = create_autospec(RemediationService, instance=True)
        remediations.latest_attempts_by_hash.return_value = {}

        self.run_import(builder, ImportBundleService(remediation_service=remediations))

        remediations.lock_account.assert_called_once_with(self.account)

    def test_a_bundle_the_validator_refuses_writes_nothing(self) -> None:
        builder = self.builder()
        entry = builder.add_document()
        builder.manifest["format_version"] = 99

        with self.assertRaises(Exception) as refused:
            self.run_import(builder)

        self.assertEqual(type(refused.exception).__name__, "BundleError")
        self.assertEqual(Remediation.objects.count(), 0)
        self.assertFalse(default_storage.exists(self.original_path(entry)))


class ImportedPartsMatchTheModelsTests(SimpleTestCase):
    """The import fills a model from an imported part's fields by name. These tests make a new
    field on either side a decision: it must be named in one place or the other."""

    @parameterized.expand(
        [
            (
                "remediation",
                ImportedRemediation,
                Remediation,
                {
                    "service_account",
                    "source",
                    "source_pdf_uri",
                    "final_output_uri",
                    "last_enqueued_at",
                },
            ),
            (
                "artifact",
                ImportedArtifact,
                RemediationArtifact,
                {"id", "remediation", "output_uri"},
            ),
            (
                "verification_result",
                ImportedVerificationResult,
                VerificationResult,
                {"id", "remediation"},
            ),
            ("content_check", ImportedContentCheck, RemediationContentCheck, {"id", "remediation"}),
        ]
    )
    def test_the_imported_fields_and_the_ones_the_service_sets_are_every_model_field(
        self, _name: str, part: type, model: type[Any], set_by_the_service: set[str]
    ) -> None:
        model_fields = {field.name for field in model._meta.concrete_fields}
        imported = {field.name for field in dataclasses.fields(part)}

        self.assertEqual(imported | set_by_the_service, model_fields)
        self.assertEqual(imported & set_by_the_service, set())


class ImportBundleServiceConcurrencyTests(TransactionTestCase):
    """Real threads and real commits, so `TransactionTestCase`. These wait on each other for
    up to a few seconds."""

    def setUp(self) -> None:
        use_temporary_storage(self)
        self.account = ServiceAccountFactory()
        self.builder = BundleBuilder(self.account, pipeline=PIPELINE)
        self.original = b"%PDF the submitted and imported file"
        self.entry = self.builder.add_document(original=self.original)

    def _in_thread(self, work: Callable[[], None]) -> threading.Thread:
        def run() -> None:
            try:
                work()
            finally:
                connections.close_all()

        thread = threading.Thread(target=run)
        thread.start()
        return thread

    def test_an_import_waits_for_a_submit_holding_the_accounts_row_and_then_sees_its_attempt(
        self,
    ) -> None:
        holding = threading.Event()
        release = threading.Event()
        outcome: list[BaseException | None] = []

        def submit() -> None:
            with transaction.atomic():
                RemediationService().lock_account(self.account)
                holding.set()
                release.wait(timeout=10)
                RemediationFactory(
                    service_account=self.account,
                    content_hash=self.entry["content_hash"],
                    status=Remediation.JobStatus.QUEUED,
                )

        def run_import() -> None:
            try:
                ImportBundleService().import_bundle(self.builder.build(), self.account)
                outcome.append(None)
            except BaseException as error:  # noqa: BLE001 - the test inspects it
                outcome.append(error)

        submitting = self._in_thread(submit)
        self.assertTrue(holding.wait(timeout=10))
        importing = self._in_thread(run_import)
        time.sleep(1)
        self.assertEqual(outcome, [], "the import should still be waiting for the lock")
        release.set()
        submitting.join(timeout=15)
        importing.join(timeout=15)

        self.assertEqual(len(outcome), 1)
        self.assertIsInstance(outcome[0], ImportConflict)
        self.assertEqual(Remediation.objects.get().source, RemediationSource.API)

    def test_a_submit_that_has_checked_but_not_yet_inserted_makes_the_import_wait(self) -> None:
        """A submit with no rate limit checks for an attempt, then stores the original, then
        inserts. The import must not slip its row in between, or the document would have a
        queued attempt beside the imported one."""
        storing = threading.Event()
        release = threading.Event()
        import_done = threading.Event()
        outcome: list[BaseException | None] = []

        class PausingStorage(FileSystemStorage):
            def save(self, name: Any, content: Any, max_length: Any = None) -> str:
                storing.set()
                release.wait(timeout=10)
                return super().save(name, content, max_length)

        def submit() -> None:
            RemediationService().get_or_create_from_upload(
                self.account, PdfUploadFactory(name="document.pdf", content=self.original)
            )

        def run_import() -> None:
            try:
                ImportBundleService().import_bundle(self.builder.build(), self.account)
                outcome.append(None)
            except BaseException as error:  # noqa: BLE001 - the test inspects it
                outcome.append(error)
            finally:
                import_done.set()

        pausing = PausingStorage(location=default_storage.location)  # type: ignore[attr-defined]
        with patch("remediation.services.remediation_service.default_storage", pausing):
            submitting = self._in_thread(submit)
            self.assertTrue(storing.wait(timeout=10))
            importing = self._in_thread(run_import)
            import_finished_early = import_done.wait(timeout=1.5)
            release.set()
            submitting.join(timeout=15)
            importing.join(timeout=15)

        self.assertFalse(import_finished_early, "the import should wait for the submit")
        self.assertIsInstance(outcome[0], ImportConflict)
        self.assertEqual(Remediation.objects.get().source, RemediationSource.API)

    def test_a_second_import_is_refused_while_the_first_is_running(self) -> None:
        writing = threading.Event()
        release = threading.Event()

        def pause_while_writing(saved: str) -> None:
            writing.set()
            release.wait(timeout=10)

        first = self._in_thread(
            lambda: ImportBundleService(storage=HookedStorage(pause_while_writing)).import_bundle(
                self.builder.build(), self.account
            )
        )
        self.assertTrue(writing.wait(timeout=10))

        with self.assertRaises(BackfillLocked):
            ImportBundleService().import_bundle(self.builder.build(), self.account)

        release.set()
        first.join(timeout=15)
        self.assertEqual(Remediation.objects.count(), 1)

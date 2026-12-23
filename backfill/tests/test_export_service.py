import hashlib
import json
import os
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from backfill.bundle.layout import BUNDLE_FORMAT_VERSION, BundleMember, FileRole
from backfill.lock import BackfillLock, BackfillLocked, BackfillLockLost
from backfill.services.export_service import ExportError, ExportService
from backfill.tests.factories import ExportableRemediationFactory
from backfill.tests.helpers import use_temporary_storage
from remediation.models import Remediation, RemediationArtifact
from remediation.services.remediation_service import RemediationService
from remediation.tests.factories import (
    PdfUploadFactory,
    RemediationArtifactFactory,
    RemediationCallbackFactory,
    RemediationContentCheckFactory,
    VerificationResultFactory,
)

SERVICE_MODULE = "backfill.services.export_service"
PIPELINE = "5.16.0"
OCR_PACKAGE_VERSION = "2.6.0"
EXPORTED_AT = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
Status = Remediation.JobStatus


def make_service(**kwargs: Any) -> ExportService:
    return ExportService(ocr_package_version=OCR_PACKAGE_VERSION, now=lambda: EXPORTED_AT, **kwargs)


@override_settings(PIPELINE_VERSION=PIPELINE)
class ExportServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.account = ServiceAccountFactory()

    def setUp(self) -> None:
        use_temporary_storage(self)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name) / "bundle.zip"
        self.partial = self.output.with_name("bundle.zip.partial")

    def read_member(self, name: str) -> bytes:
        with zipfile.ZipFile(self.output) as bundle:
            return bundle.read(name)

    def read_manifest(self) -> dict:
        return json.loads(self.read_member(BundleMember.MANIFEST))

    def member_names(self) -> list[str]:
        with zipfile.ZipFile(self.output) as bundle:
            return bundle.namelist()

    def export(self) -> dict:
        make_service().export(self.account, self.output)
        return self.read_manifest()

    def remediation(self, **kwargs: object) -> Remediation:
        kwargs.setdefault("service_account", self.account)
        kwargs.setdefault("pipeline_version", PIPELINE)
        return ExportableRemediationFactory(**kwargs)

    # --- what the manifest says -------------------------------------------------------

    def test_the_manifest_says_what_the_bundle_is(self) -> None:
        self.remediation()

        manifest = self.export()

        self.assertEqual(manifest["format_version"], BUNDLE_FORMAT_VERSION)
        self.assertEqual(manifest["exported_at"], "2026-12-23T09:30:00Z")
        self.assertEqual(
            manifest["service_account"],
            {
                "id": self.account.id,
                "name": self.account.name,
                "organization": self.account.organization.name,
            },
        )
        self.assertEqual(manifest["versions"]["pipeline"], PIPELINE)
        self.assertEqual(manifest["versions"]["opendataloader_pdf"], OCR_PACKAGE_VERSION)

    def test_the_pipeline_version_is_the_one_the_service_was_given(self) -> None:
        self.remediation(pipeline_version="9.9.9")

        make_service(pipeline_version="9.9.9").export(self.account, self.output)

        manifest = self.read_manifest()
        self.assertEqual(manifest["versions"]["pipeline"], "9.9.9")

    def test_verapdf_versions_are_the_distinct_ones_found_sorted(self) -> None:
        for number, version in enumerate(["1.30.2", "1.28.1", "1.30.2"]):
            VerificationResultFactory(
                remediation=self.remediation(original_bytes=f"%PDF {number}".encode()),
                step=RemediationArtifact.Step.POSTCHECK,
                verapdf_version=version,
            )

        self.assertEqual(self.export()["versions"]["verapdf"], ["1.28.1", "1.30.2"])

    def test_an_entry_holds_the_row_its_steps_verdicts_and_content_check(self) -> None:
        remediation = self.remediation(status=Status.NONCOMPLIANT, error="two rules failed")
        RemediationArtifactFactory(
            remediation=remediation,
            step=RemediationArtifact.Step.OCR,
            status=RemediationArtifact.StepStatus.COMPLETED,
        )
        VerificationResultFactory(
            remediation=remediation,
            step=RemediationArtifact.Step.POSTCHECK,
            is_compliant=False,
            failed_rules=[{"clause": "7.1", "severity": "major"}],
        )
        RemediationContentCheckFactory(
            remediation=remediation, manual_review_items=["fix link text"]
        )

        (entry,) = self.export()["remediations"]

        self.assertEqual(entry["id"], str(remediation.id))
        self.assertEqual(entry["status"], "noncompliant")
        self.assertEqual(entry["error"], "two rules failed")
        self.assertEqual(entry["content_hash"], remediation.content_hash)
        self.assertEqual(entry["original_filename"], "document.pdf")
        self.assertEqual(entry["pipeline_version"], PIPELINE)
        self.assertEqual([a["step"] for a in entry["artifacts"]], ["ocr"])
        self.assertEqual(entry["verification_results"][0]["failed_rules"][0]["clause"], "7.1")
        self.assertEqual(entry["content_check"]["manual_review_items"], ["fix link text"])

    def test_an_entry_without_a_content_check_says_none(self) -> None:
        self.remediation()

        (entry,) = self.export()["remediations"]

        self.assertIsNone(entry["content_check"])

    def test_callback_urls_are_not_exported(self) -> None:
        remediation = self.remediation()
        callback = RemediationCallbackFactory(remediation=remediation)

        self.export()

        self.assertNotIn(callback.callback_url.encode(), self.read_member(BundleMember.MANIFEST))

    # --- what is exported -------------------------------------------------------------

    @parameterized.expand(
        [
            ("compliant", Status.COMPLIANT),
            ("noncompliant", Status.NONCOMPLIANT),
            ("error", Status.ERROR),
            ("skipped", Status.SKIPPED),
        ]
    )
    def test_every_finished_outcome_is_exported(self, _name: str, status: Status) -> None:
        self.remediation(status=status)

        (entry,) = self.export()["remediations"]

        self.assertEqual(entry["status"], status.value)

    @parameterized.expand([("queued", Status.QUEUED), ("running", Status.RUNNING)])
    def test_a_document_still_unfinished_is_skipped_and_counted(
        self, _name: str, status: Status
    ) -> None:
        self.remediation()
        unfinished = self.remediation(status=status, has_final=False, original_bytes=b"%PDF other")

        result = make_service().export(self.account, self.output)

        manifest = self.read_manifest()
        self.assertEqual(len(manifest["remediations"]), 1)
        self.assertEqual(manifest["unfinished_documents_skipped"], 1)
        self.assertEqual(result.skipped_unfinished, [(unfinished.content_hash, status.value)])

    def test_only_the_latest_attempt_of_a_document_is_exported(self) -> None:
        older = self.remediation(status=Status.ERROR, has_final=False)
        newer = self.remediation(original_bytes=older_bytes_of(older))

        (entry,) = self.export()["remediations"]

        self.assertEqual(entry["id"], str(newer.id))

    def test_an_unfinished_latest_attempt_does_not_bring_back_an_older_finished_one(self) -> None:
        self.remediation(status=Status.ERROR, has_final=False)
        self.remediation(status=Status.QUEUED, has_final=False)

        with self.assertRaisesMessage(ExportError, "no finished results"):
            make_service().export(self.account, self.output)

    def test_another_accounts_results_are_not_exported(self) -> None:
        self.remediation()
        ExportableRemediationFactory(pipeline_version=PIPELINE, original_bytes=b"%PDF theirs")

        self.assertEqual(len(self.export()["remediations"]), 1)

    # --- the files --------------------------------------------------------------------

    def test_the_original_and_final_pdfs_are_copied_with_their_hash_and_size(self) -> None:
        remediation = self.remediation(original_bytes=b"%PDF-1.4 one", final_bytes=b"%PDF-1.4 two!")

        (entry,) = self.export()["remediations"]

        folder = f"{BundleMember.FILES_DIR}/{remediation.id}"
        self.assertEqual(
            self.read_member(f"{folder}/{FileRole.ORIGINAL.filename}"), b"%PDF-1.4 one"
        )
        self.assertEqual(self.read_member(f"{folder}/{FileRole.FINAL.filename}"), b"%PDF-1.4 two!")
        self.assertEqual(
            entry["files"],
            {
                "original": {
                    "path": f"{BundleMember.FILES_DIR}/{remediation.id}/{FileRole.ORIGINAL.filename}",
                    "sha256": hashlib.sha256(b"%PDF-1.4 one").hexdigest(),
                    "size": 12,
                },
                "final": {
                    "path": f"{BundleMember.FILES_DIR}/{remediation.id}/{FileRole.FINAL.filename}",
                    "sha256": hashlib.sha256(b"%PDF-1.4 two!").hexdigest(),
                    "size": 13,
                },
            },
        )

    def test_a_result_with_no_final_pdf_says_none(self) -> None:
        remediation = self.remediation(status=Status.ERROR, has_final=False)

        (entry,) = self.export()["remediations"]

        self.assertIsNone(entry["files"]["final"])
        final = f"{BundleMember.FILES_DIR}/{remediation.id}/{FileRole.FINAL.filename}"
        self.assertNotIn(final, self.member_names())

    # --- refusals leave nothing behind -------------------------------------------------

    def assert_refused_and_nothing_written(self, message: str) -> None:
        with self.assertRaisesMessage(ExportError, message):
            make_service().export(self.account, self.output)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.partial.exists())

    def test_a_row_from_another_pipeline_version_refuses_the_export(self) -> None:
        self.remediation()
        self.remediation(pipeline_version="5.15.0", original_bytes=b"%PDF old")

        self.assert_refused_and_nothing_written("5.15.0")

    def test_an_original_that_does_not_match_its_hash_refuses_the_export(self) -> None:
        remediation = self.remediation()
        Remediation.objects.filter(pk=remediation.pk).update(content_hash="b" * 64)

        self.assert_refused_and_nothing_written(str(remediation.id))

    def test_a_missing_stored_file_refuses_the_export(self) -> None:
        remediation = self.remediation()
        default_storage.delete(remediation.final_output_uri)

        self.assert_refused_and_nothing_written(str(remediation.id))

    def test_no_finished_results_refuses_the_export(self) -> None:
        self.assert_refused_and_nothing_written("no finished results")

    def test_an_existing_output_file_is_never_overwritten(self) -> None:
        self.remediation()
        self.output.write_text("mine")

        with self.assertRaisesMessage(ExportError, "already exists"):
            make_service().export(self.account, self.output)

        self.assertEqual(self.output.read_text(), "mine")

    def test_a_leftover_partial_file_is_refused_not_reused(self) -> None:
        self.remediation()
        self.partial.write_text("left over")

        with self.assertRaisesMessage(ExportError, "bundle.zip.partial"):
            make_service().export(self.account, self.output)

    def test_a_finished_export_leaves_no_partial_file(self) -> None:
        self.remediation()

        self.export()

        self.assertFalse(self.partial.exists())

    def test_the_bundle_file_is_closed_to_everyone_but_the_owner(self) -> None:
        self.remediation()

        self.export()

        self.assertEqual(self.output.stat().st_mode & 0o077, 0)

    def test_a_failed_final_rename_leaves_no_partial_file(self) -> None:
        self.remediation()

        with (
            patch.object(Path, "rename", side_effect=OSError("disk")),
            self.assertRaises(OSError),
        ):
            make_service().export(self.account, self.output)

        self.assertFalse(self.partial.exists())

    def test_the_zip_is_flushed_to_disk_before_it_gets_its_final_name(self) -> None:
        self.remediation()
        seen: list[tuple[bool, bool]] = []
        real_fsync = os.fsync

        def fsync_and_look(descriptor: int) -> None:
            seen.append((self.partial.exists(), self.output.exists()))
            real_fsync(descriptor)

        with patch("backfill.services.export_service.os.fsync", side_effect=fsync_and_look):
            make_service().export(self.account, self.output)

        # The first sync is the zip (still under its temporary name), the next the folder.
        self.assertEqual(seen[0], (True, False))
        self.assertEqual(len(seen), 2)

    def test_a_failure_after_the_rename_leaves_no_bundle_behind(self) -> None:
        self.remediation()

        with (
            patch.object(ExportService, "_sync_folder", side_effect=OSError("disk gone")),
            self.assertRaisesMessage(OSError, "disk gone"),
        ):
            make_service().export(self.account, self.output)

        self.assertFalse(self.output.exists())
        self.assertFalse(self.partial.exists())

    def test_a_file_that_appears_while_the_export_runs_is_not_overwritten(self) -> None:
        self.remediation()
        real_copy = ExportService._copy_result_pdfs

        def copy_then_someone_creates_the_output(service: ExportService, *args: Any) -> Any:
            result = real_copy(service, *args)
            self.output.write_text("appeared meanwhile")
            return result

        with (
            patch.object(ExportService, "_copy_result_pdfs", copy_then_someone_creates_the_output),
            self.assertRaisesMessage(ExportError, "already exists"),
        ):
            make_service().export(self.account, self.output)

        self.assertEqual(self.output.read_text(), "appeared meanwhile")
        self.assertFalse(self.partial.exists())

    def test_the_output_is_checked_after_the_lock_is_taken(self) -> None:
        # A run that waited behind another one must see the bundle that one made.
        self.remediation()
        service = make_service()
        original_lock_enter = BackfillLock.__enter__

        def make_output_then_lock(lock: BackfillLock) -> BackfillLock:
            self.output.write_text("made while we waited")
            return original_lock_enter(lock)

        with (
            patch.object(BackfillLock, "__enter__", make_output_then_lock),
            self.assertRaisesMessage(ExportError, "already exists"),
        ):
            service.export(self.account, self.output)

    def test_the_stored_paths_in_the_factory_match_what_an_upload_stores(self) -> None:
        # The factory spells out the ADR 0008 layout; this fails if the app's layout moves.
        content = b"%PDF-1.4 uploaded"
        remediation, _ = RemediationService().get_or_create_from_upload(
            self.account, PdfUploadFactory(name="test.pdf", content=content)
        )

        expected = ExportableRemediationFactory.stub(
            service_account=self.account, original_bytes=content, original_filename="test.pdf"
        )

        self.assertEqual(remediation.source_pdf_uri, expected.source_pdf_uri)

    def test_a_lock_lost_part_way_stops_the_export_and_removes_the_partial_file(self) -> None:
        self.remediation()

        with (
            patch.object(BackfillLock, "assert_held", side_effect=BackfillLockLost("gone")),
            self.assertRaises(BackfillLockLost),
        ):
            make_service().export(self.account, self.output)

        self.assertFalse(self.output.exists())
        self.assertFalse(self.partial.exists())

    def test_the_rows_are_read_in_one_snapshot_that_ends_before_any_file_is_copied(self) -> None:
        self.remediation()
        events: list[str] = []

        @contextmanager
        def recording_snapshot() -> Iterator[None]:
            events.append("snapshot opened")
            yield
            events.append("snapshot closed")

        real_read = RemediationService.latest_attempts_with_results
        real_copy = ExportService._copy_and_hash_pdf

        def read(service: RemediationService, account: object) -> list[Remediation]:
            events.append("rows read")
            return real_read(service, account)

        def copy(service: ExportService, *args: Any) -> Any:
            events.append("file copied")
            return real_copy(service, *args)

        with (
            patch(f"{SERVICE_MODULE}.repeatable_read_snapshot", recording_snapshot),
            patch.object(RemediationService, "latest_attempts_with_results", read),
            patch.object(ExportService, "_copy_and_hash_pdf", copy),
        ):
            make_service().export(self.account, self.output)

        self.assertEqual(events[:3], ["snapshot opened", "rows read", "snapshot closed"])
        self.assertIn("file copied", events[3:])

    def test_a_lock_lost_during_the_last_copy_stops_the_export_before_it_is_published(self) -> None:
        # One check per result, then one more just before the file is renamed into place.
        self.remediation()

        with (
            patch.object(BackfillLock, "assert_held", side_effect=[None, BackfillLockLost("gone")]),
            self.assertRaises(BackfillLockLost),
        ):
            make_service().export(self.account, self.output)

        self.assertFalse(self.output.exists())
        self.assertFalse(self.partial.exists())

    def test_a_file_made_by_someone_else_in_the_meantime_is_not_deleted(self) -> None:
        self.remediation()
        self.partial.write_text("not ours")

        with (
            patch.object(ExportService, "_refuse_existing"),
            self.assertRaises(FileExistsError),
        ):
            make_service().export(self.account, self.output)

        self.assertEqual(self.partial.read_text(), "not ours")

    def test_a_local_write_problem_is_not_reported_as_a_missing_stored_pdf(self) -> None:
        self.remediation()

        with (
            patch.object(zipfile.ZipFile, "open", side_effect=FileNotFoundError("local disk")),
            self.assertRaises(FileNotFoundError),
        ):
            make_service().export(self.account, self.output)

    def test_the_bundle_is_a_whole_zip_whose_last_member_is_the_manifest(self) -> None:
        self.remediation()

        self.export()

        with zipfile.ZipFile(self.output) as bundle:
            self.assertIsNone(bundle.testzip())
        self.assertEqual(self.member_names()[-1], BundleMember.MANIFEST)

    def test_the_pdfs_are_stored_without_recompression(self) -> None:
        self.remediation()

        self.export()

        with zipfile.ZipFile(self.output) as bundle:
            pdfs = [info for info in bundle.infolist() if info.filename != BundleMember.MANIFEST]
            self.assertTrue(pdfs)
            self.assertEqual({info.compress_type for info in pdfs}, {zipfile.ZIP_STORED})

    def test_it_cannot_run_while_a_backfill_run_holds_the_lock(self) -> None:
        self.remediation()

        with BackfillLock(), self.assertRaises(BackfillLocked):
            make_service().export(self.account, self.output)


def older_bytes_of(remediation: Remediation) -> bytes:
    """The original bytes behind `remediation`, so a second attempt is the same document."""
    with default_storage.open(remediation.source_pdf_uri, "rb") as stored:
        return stored.read()

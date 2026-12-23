import hashlib
import io
import json
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

from django.test import SimpleTestCase, TestCase, override_settings
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from backfill.bundle.layout import (
    BundleManifestKey,
    BundleMember,
    EntryKey,
    FileEntryKey,
    FileRole,
    VersionKey,
)
from backfill.bundle.validator import BundleError, BundleValidator, ImportBundle
from backfill.services.export_service import ExportService
from backfill.tests.factories import ExportableRemediationFactory
from backfill.tests.helpers import BundleBuilder, use_temporary_storage
from remediation.models import Remediation
from remediation.tests.factories import RemediationContentCheckFactory, VerificationResultFactory

PIPELINE = "5.16.0"
NOW = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
Change = Callable[[BundleBuilder], None]


def make_validator(**kwargs: Any) -> BundleValidator:
    return BundleValidator(pipeline_version=PIPELINE, now=lambda: NOW, **kwargs)


class BundleValidatorTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.account = ServiceAccountFactory.build(id=7)

    def builder(self, documents: int = 2) -> BundleBuilder:
        builder = BundleBuilder(self.account, pipeline=PIPELINE)
        for _ in range(documents):
            builder.add_document()
        return builder

    def validate(self, builder: BundleBuilder, **kwargs: Any) -> ImportBundle:
        return make_validator(**kwargs).validate(builder.build(), self.account)

    def refused(self, builder: BundleBuilder, message: str, **kwargs: Any) -> None:
        with self.assertRaisesRegex(BundleError, message):
            self.validate(builder, **kwargs)

    # --- a good bundle -----------------------------------------------------------------

    def test_a_good_bundle_is_read_into_its_documents(self) -> None:
        builder = self.builder()
        first = builder.manifest[BundleManifestKey.REMEDIATIONS][0]

        bundle = self.validate(builder)

        self.assertEqual(len(bundle.results), 2)
        self.assertEqual(bundle.versions.pipeline, PIPELINE)
        self.assertEqual(bundle.exported_at, datetime(2026, 12, 23, 9, 30, tzinfo=UTC))
        result = bundle.results[0]
        self.assertEqual(result.remediation.id, UUID(first["id"]))
        self.assertEqual(result.remediation.content_hash, first["content_hash"])
        self.assertEqual(result.remediation.original_filename, "document.pdf")
        self.assertEqual(result.remediation.pipeline_version, PIPELINE)
        self.assertEqual(result.remediation.created_at, datetime(2026, 12, 1, 10, 0, tzinfo=UTC))
        self.assertEqual([artifact.step for artifact in result.artifacts], ["precheck"])
        self.assertIsNone(result.content_check)
        self.assertEqual(result.files[FileRole.ORIGINAL].path, f"files/{first['id']}/original.pdf")
        self.assertEqual(
            result.files[FileRole.FINAL].sha256, first[EntryKey.FILES]["final"]["sha256"]
        )

    def test_a_result_with_verdicts_and_a_content_check_keeps_them(self) -> None:
        builder = BundleBuilder(self.account, pipeline=PIPELINE)
        builder.add_document(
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

        result = self.validate(builder).results[0]

        self.assertEqual(result.verification_results[0].failed_rules, [{"severity": "major"}])
        assert result.content_check is not None
        self.assertEqual(result.content_check.manual_review_items, ["alt text"])

    def test_a_result_with_no_final_pdf_has_none(self) -> None:
        builder = BundleBuilder(self.account, pipeline=PIPELINE)
        builder.add_document(final=None, status="error", error="boom")

        result = self.validate(builder).results[0]

        self.assertIsNone(result.files[FileRole.FINAL])
        self.assertEqual(result.remediation.error, "boom")

    def test_an_empty_final_pdf_is_a_real_file(self) -> None:
        builder = BundleBuilder(self.account, pipeline=PIPELINE)
        builder.add_document(final=b"")

        self.assertEqual(self.validate(builder).results[0].files[FileRole.FINAL].size, 0)  # type: ignore[union-attr]

    # --- the file itself -----------------------------------------------------------------

    @parameterized.expand(
        [
            ("not_a_zip", b"definitely not a zip"),
            ("empty", b""),
        ]
    )
    def test_a_file_that_is_not_a_zip_is_refused(self, _name: str, content: bytes) -> None:
        with self.assertRaisesRegex(BundleError, "not an export zip"):
            make_validator().validate(io.BytesIO(content), self.account)

    def test_a_bundle_with_no_manifest_is_refused(self) -> None:
        builder = self.builder()
        file = builder.build()
        # Rebuild without the manifest: members only.
        stripped = io.BytesIO()
        with zipfile.ZipFile(file) as source, zipfile.ZipFile(stripped, "w") as target:
            for info in source.infolist():
                if info.filename != BundleMember.MANIFEST:
                    target.writestr(info.filename, source.read(info))
        stripped.seek(0)

        with self.assertRaisesRegex(BundleError, "manifest.json"):
            make_validator().validate(stripped, self.account)

    @parameterized.expand(
        [
            ("not_json", b"{not json"),
            ("a_list", b"[]"),
            ("a_string", b'"hello"'),
            ("not_utf8", b"\xff\xfe\x00"),
        ]
    )
    def test_a_manifest_that_is_not_a_json_object_is_refused(
        self, _name: str, content: bytes
    ) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            bundle.writestr(BundleMember.MANIFEST, content)
        buffer.seek(0)

        with self.assertRaisesRegex(BundleError, "manifest.json is not"):
            make_validator().validate(buffer, self.account)

    def test_a_manifest_that_repeats_a_key_is_refused(self) -> None:
        # `json.loads` would silently keep the last one, so two readers could see two manifests.
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            bundle.writestr(BundleMember.MANIFEST, b'{"format_version": 1, "format_version": 1}')
        buffer.seek(0)

        with self.assertRaisesRegex(BundleError, "repeats the key 'format_version'"):
            make_validator().validate(buffer, self.account)

    @parameterized.expand(
        [
            ("nan", b"NaN"),
            ("infinity", b"Infinity"),
            ("minus_infinity", b"-Infinity"),
            # Not the word, but a number too big for a float: Python reads it as infinity.
            ("too_big", b"1e999"),
            ("too_big_negative", b"-1e999"),
        ]
    )
    def test_a_manifest_with_a_number_json_does_not_allow_is_refused(
        self, _name: str, constant: bytes
    ) -> None:
        # Python reads these, but Postgres cannot store them in a JSON column.
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            bundle.writestr(BundleMember.MANIFEST, b'{"a": [' + constant + b"]}")
        buffer.seek(0)

        with self.assertRaisesRegex(BundleError, "not valid JSON"):
            make_validator().validate(buffer, self.account)

    def test_a_manifest_over_the_size_limit_is_refused_before_it_is_read(self) -> None:
        self.refused(self.builder(), "too large", max_manifest_bytes=50)

    # --- format, account and release -----------------------------------------------------

    @parameterized.expand(
        [
            ("older", 1),
            ("newer", 3),
            ("zero", 0),
            ("a_string", "1"),
            ("true", True),
            ("a_float", 1.0),
            ("none", None),
        ]
    )
    def test_a_format_version_it_does_not_know_is_refused(self, _name: str, value: Any) -> None:
        builder = self.builder()
        builder.manifest[BundleManifestKey.FORMAT_VERSION] = value

        self.refused(builder, "format version")

    def test_a_missing_format_version_is_refused(self) -> None:
        builder = self.builder()
        del builder.manifest[BundleManifestKey.FORMAT_VERSION]

        self.refused(builder, "format version")

    @parameterized.expand(
        [
            ("another_name", "name", "someone-else"),
            ("another_organization", "organization", "Another County"),
        ]
    )
    def test_a_bundle_for_another_account_is_refused(
        self, _name: str, key: str, value: Any
    ) -> None:
        builder = self.builder()
        builder.manifest[BundleManifestKey.SERVICE_ACCOUNT][key] = value

        self.refused(builder, "for service account")

    def test_a_bundle_made_for_an_account_with_another_id_is_accepted(self) -> None:
        # The id is given out by each database, so a local account cannot carry staging's id;
        # name and organization already name one account (ADR 0050).
        builder = self.builder()
        builder.manifest[BundleManifestKey.SERVICE_ACCOUNT]["id"] = self.account.id + 1

        self.assertEqual(len(self.validate(builder).results), 2)

    def test_the_account_message_says_who_the_bundle_is_for_and_who_it_is_being_loaded_into(
        self,
    ) -> None:
        builder = self.builder()
        builder.manifest[BundleManifestKey.SERVICE_ACCOUNT]["name"] = "someone-else"

        with self.assertRaises(BundleError) as caught:
            self.validate(builder)

        self.assertIn("someone-else", str(caught.exception))
        self.assertIn(self.account.name, str(caught.exception))

    def test_the_account_is_checked_before_the_documents(self) -> None:
        builder = self.builder()
        builder.manifest[BundleManifestKey.SERVICE_ACCOUNT]["name"] = "someone-else"
        builder.manifest[BundleManifestKey.REMEDIATIONS][0]["id"] = "not-a-uuid"

        self.refused(builder, "for service account")

    def test_a_bundle_from_another_pipeline_version_is_refused(self) -> None:
        # Its documents agree with its header: only the release itself is wrong.
        builder = self.builder()
        builder.manifest[BundleManifestKey.VERSIONS][VersionKey.PIPELINE] = "5.15.0"
        for entry in builder.manifest[BundleManifestKey.REMEDIATIONS]:
            entry["pipeline_version"] = "5.15.0"

        self.refused(builder, "made by release '5.15.0', but this is release '5.16.0'")

    def test_a_document_from_another_pipeline_version_is_refused(self) -> None:
        builder = self.builder()
        builder.manifest[BundleManifestKey.REMEDIATIONS][1]["pipeline_version"] = "5.15.0"

        self.refused(builder, "pipeline version")

    def test_a_malformed_header_is_refused_with_where_it_is_wrong(self) -> None:
        builder = self.builder()
        builder.manifest[BundleManifestKey.VERSIONS] = "nope"

        self.refused(builder, "versions")

    # --- the documents -----------------------------------------------------------------

    def test_a_bundle_with_no_documents_is_refused(self) -> None:
        self.refused(self.builder(documents=0), "no documents")

    def test_a_bad_document_is_refused_and_named(self) -> None:
        builder = self.builder()
        entry = builder.manifest[BundleManifestKey.REMEDIATIONS][1]
        entry["status"] = "running"

        with self.assertRaises(BundleError) as caught:
            self.validate(builder)

        self.assertIn("remediations", str(caught.exception))
        self.assertIn("status", str(caught.exception))

    def test_a_long_list_of_problems_is_cut_short(self) -> None:
        builder = self.builder(documents=30)
        for entry in builder.manifest[BundleManifestKey.REMEDIATIONS]:
            entry["status"] = "running"

        with self.assertRaises(BundleError) as caught:
            self.validate(builder)

        self.assertLess(len(str(caught.exception).splitlines()), 15)
        self.assertIn("more", str(caught.exception))

    def test_two_documents_with_the_same_id_are_refused(self) -> None:
        builder = self.builder(documents=1)
        builder.add_document(document_id=builder.manifest[BundleManifestKey.REMEDIATIONS][0]["id"])

        self.refused(builder, "same id")

    def test_two_documents_with_the_same_file_are_refused(self) -> None:
        builder = self.builder()
        entries = builder.manifest[BundleManifestKey.REMEDIATIONS]
        entries[1]["content_hash"] = entries[0]["content_hash"]

        self.refused(builder, "same file|same document")

    # --- members of the zip --------------------------------------------------------------

    def test_a_member_that_is_not_in_the_manifest_is_refused(self) -> None:
        builder = self.builder()
        builder.extra_members.append(("files/extra.pdf", b"%PDF"))

        self.refused(builder, "not listed")

    def test_a_member_the_manifest_lists_but_the_zip_lacks_is_refused(self) -> None:
        builder = self.builder()
        del builder.members[next(iter(builder.members))]

        self.refused(builder, "missing")

    def test_a_member_name_that_appears_twice_is_refused(self) -> None:
        builder = self.builder()
        name = next(iter(builder.members))
        builder.extra_members.append((name, builder.members[name]))

        self.refused(builder, "more than once")

    def test_a_folder_entry_is_refused(self) -> None:
        builder = self.builder()
        builder.extra_members.append(("files/", b""))

        self.refused(builder, "folder")

    def test_the_manifest_listing_a_path_of_its_own_choice_is_refused(self) -> None:
        # The member exists under that name, but only the fixed name is ever used.
        builder = self.builder()
        entry = builder.manifest[BundleManifestKey.REMEDIATIONS][0]
        original = entry[EntryKey.FILES]["original"]
        builder.members["elsewhere/original.pdf"] = builder.members.pop(original[FileEntryKey.PATH])
        original[FileEntryKey.PATH] = "elsewhere/original.pdf"

        self.refused(builder, "remediations")

    def test_a_member_whose_size_differs_from_the_manifest_is_refused(self) -> None:
        builder = self.builder()
        entry = builder.manifest[BundleManifestKey.REMEDIATIONS][0]
        entry[EntryKey.FILES]["original"][FileEntryKey.SIZE] += 1

        self.refused(builder, "size")

    # --- the PDFs --------------------------------------------------------------------------

    def test_a_pdf_that_does_not_match_the_manifest_hash_is_refused(self) -> None:
        builder = self.builder()
        entry = builder.manifest[BundleManifestKey.REMEDIATIONS][0]
        path = entry[EntryKey.FILES]["final"][FileEntryKey.PATH]
        # Same size, different bytes: only the hash can tell.
        builder.members[path] = b"!" * len(builder.members[path])

        self.refused(builder, "SHA-256")

    def test_an_original_that_does_not_match_the_rows_content_hash_is_refused(self) -> None:
        builder = self.builder()
        entry = builder.manifest[BundleManifestKey.REMEDIATIONS][0]
        entry["content_hash"] = hashlib.sha256(b"some other file").hexdigest()

        self.refused(builder, "content hash|its hash")

    def test_the_hash_check_names_the_document(self) -> None:
        builder = self.builder()
        entry = builder.manifest[BundleManifestKey.REMEDIATIONS][0]
        entry["content_hash"] = hashlib.sha256(b"some other file").hexdigest()

        with self.assertRaises(BundleError) as caught:
            self.validate(builder)

        self.assertIn(entry["id"], str(caught.exception))

    def test_nothing_is_read_from_the_database(self) -> None:
        # `SimpleTestCase` forbids queries, so a pass here means the validator made none.
        self.validate(self.builder())


@override_settings(PIPELINE_VERSION=PIPELINE)
class BundleValidatorReadsWhatTheExportWritesTests(TestCase):
    """The export's own bundle goes through the import's validator: the two formats cannot drift."""

    def test_a_real_export_is_read(self) -> None:
        use_temporary_storage(self)
        account = ServiceAccountFactory()
        done = ExportableRemediationFactory(
            service_account=account, pipeline_version=PIPELINE, original_bytes=b"%PDF one"
        )
        VerificationResultFactory(remediation=done, step="postcheck", verapdf_version="1.28.1")
        RemediationContentCheckFactory(remediation=done)
        failed = ExportableRemediationFactory(
            service_account=account,
            pipeline_version=PIPELINE,
            original_bytes=b"%PDF two",
            status=Remediation.JobStatus.ERROR,
            error="  raw error text\n",
            has_final=False,
        )
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        output = Path(folder.name) / "bundle.zip"
        ExportService(ocr_package_version="2.6.0", now=lambda: NOW).export(account, output)

        with output.open("rb") as file:
            # The exported rows carry the real time, so the fixed NOW would call them future.
            bundle = BundleValidator(pipeline_version=PIPELINE).validate(file, account)

        by_id = {result.remediation.id: result for result in bundle.results}
        self.assertEqual(set(by_id), {done.id, failed.id})
        self.assertEqual(by_id[failed.id].remediation.error, "  raw error text\n")
        self.assertIsNone(by_id[failed.id].files[FileRole.FINAL])
        self.assertIsNotNone(by_id[done.id].files[FileRole.FINAL])
        self.assertIsNotNone(by_id[done.id].content_check)
        self.assertEqual(len(by_id[done.id].verification_results), 1)
        with zipfile.ZipFile(output) as written:
            manifest = json.loads(written.read(BundleMember.MANIFEST))
        self.assertEqual(manifest[BundleManifestKey.VERSIONS][VersionKey.PIPELINE], PIPELINE)

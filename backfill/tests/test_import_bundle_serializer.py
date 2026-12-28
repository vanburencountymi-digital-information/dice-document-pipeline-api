from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from django.test import SimpleTestCase
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from backfill.bundle.layout import (
    AccountKey,
    BundleManifestKey,
    EntryKey,
    FileEntryKey,
    FileRole,
    VersionKey,
)
from backfill.serializers.export_bundle_serializer import (
    ExportArtifactSerializer,
    ExportContentCheckSerializer,
    ExportRemediationSerializer,
    ExportServiceAccountSerializer,
    ExportVerificationResultSerializer,
)
from backfill.serializers.import_bundle_serializer import (
    NOW_CONTEXT_KEY,
    ImportArtifactSerializer,
    ImportBundleHeaderSerializer,
    ImportBundleSerializer,
    ImportFileSerializer,
    ImportFilesSerializer,
    ImportRemediationSerializer,
    ImportServiceAccountSerializer,
    ImportVersionsSerializer,
)
from backfill.tests.helpers import BundleBuilder
from remediation.models import VERSION_MAX_LENGTH

NOW = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
PIPELINE = "5.16.0"
Change = Callable[[dict[str, Any]], None]


def check(entry: dict[str, Any]) -> ImportRemediationSerializer:
    serializer = ImportRemediationSerializer(data=entry, context={NOW_CONTEXT_KEY: NOW})
    serializer.is_valid()
    return serializer


class ImportSerializerNamesTests(SimpleTestCase):
    """The import reads the keys the export writes: a field added to one and not the other fails
    here, not in a run."""

    def test_the_manifest_keys_are_the_ones_the_format_names(self) -> None:
        names = set(ImportBundleHeaderSerializer().fields) | {BundleManifestKey.REMEDIATIONS}

        self.assertEqual(names, {key.value for key in BundleManifestKey})
        self.assertEqual(set(ImportBundleSerializer().fields), names)

    def test_the_other_blocks_have_the_keys_the_export_writes(self) -> None:
        self.assertEqual(
            set(ImportServiceAccountSerializer().fields),
            set(ExportServiceAccountSerializer().fields),
        )
        self.assertEqual(
            set(ImportServiceAccountSerializer().fields), {key.value for key in AccountKey}
        )
        self.assertEqual(set(ImportVersionsSerializer().fields), {key.value for key in VersionKey})
        self.assertEqual(set(ImportFilesSerializer().fields), {role.value for role in FileRole})
        self.assertEqual(set(ImportFileSerializer().fields), {key.value for key in FileEntryKey})

    def test_the_entry_keys_the_reader_takes_out_are_fields_of_an_entry(self) -> None:
        self.assertEqual(
            {key.value for key in EntryKey},
            {"artifacts", "verification_results", "content_check", "files"},
        )
        self.assertLessEqual(
            {key.value for key in EntryKey}, set(ImportRemediationSerializer().fields)
        )

    def test_an_entry_has_the_export_fields_and_its_files(self) -> None:
        serializer = ImportRemediationSerializer()

        self.assertEqual(
            set(serializer.fields),
            set(ExportRemediationSerializer().fields) | {EntryKey.FILES},
        )
        self.assertEqual(
            set(serializer.fields["artifacts"].child.fields), set(ExportArtifactSerializer().fields)
        )
        self.assertEqual(
            set(serializer.fields["verification_results"].child.fields),
            set(ExportVerificationResultSerializer().fields),
        )
        self.assertEqual(
            set(serializer.fields["content_check"].fields),
            set(ExportContentCheckSerializer().fields),
        )


class ImportStepNamesTests(SimpleTestCase):
    def test_a_page_orientation_step_can_be_imported(self) -> None:
        step = ImportArtifactSerializer().fields["step"]

        self.assertEqual(step.run_validation("page_orientation"), "page_orientation")


class ImportVersionsSerializerTests(SimpleTestCase):
    GOOD = {"pipeline": "5.16.0", "opendataloader_pdf": "2.6.0", "verapdf": ["1.28.1"]}

    def test_good_versions_are_valid(self) -> None:
        self.assertTrue(ImportVersionsSerializer(data=self.GOOD).is_valid())

    @parameterized.expand(
        [
            ("pipeline", {"pipeline": "1" * (VERSION_MAX_LENGTH + 1)}),
            ("package", {"opendataloader_pdf": "1" * (VERSION_MAX_LENGTH + 1)}),
            ("verapdf", {"verapdf": ["1" * (VERSION_MAX_LENGTH + 1)]}),
        ]
    )
    def test_a_version_longer_than_the_columns_it_goes_into_is_refused(
        self, _name: str, change: dict[str, Any]
    ) -> None:
        self.assertFalse(ImportVersionsSerializer(data=self.GOOD | change).is_valid())


class ImportRemediationSerializerTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.account = ServiceAccountFactory.build(id=7)

    def entry(self) -> dict[str, Any]:
        builder = BundleBuilder(self.account, pipeline=PIPELINE)
        return builder.add_document()

    def test_a_good_entry_is_valid(self) -> None:
        serializer = check(self.entry())

        self.assertEqual(serializer.errors, {})

    def test_error_text_is_kept_exactly_as_written(self) -> None:
        text = "  Traceback (most recent call last):\n  <b>not html</b>\n"
        entry = self.entry() | {"error": text}
        entry["artifacts"][0]["error"] = text

        data = check(entry).validated_data

        self.assertEqual(data["error"], text)
        self.assertEqual(data["artifacts"][0]["error"], text)

    def test_a_hash_in_capitals_is_read_as_lowercase(self) -> None:
        entry = self.entry()
        entry["content_hash"] = entry["content_hash"].upper()

        self.assertEqual(check(entry).validated_data["content_hash"], entry["content_hash"].lower())

    @parameterized.expand(
        [
            ("queued", lambda e: e.update(status="queued")),
            ("running", lambda e: e.update(status="running")),
            ("unknown_status", lambda e: e.update(status="weird")),
            ("id_not_a_uuid", lambda e: e.update(id="not-a-uuid")),
            ("hash_too_short", lambda e: e.update(content_hash="abc123")),
            ("hash_not_hex", lambda e: e.update(content_hash="z" * 64)),
            ("empty_filename", lambda e: e.update(original_filename="")),
            ("filename_with_slash", lambda e: e.update(original_filename="a/b.pdf")),
            ("filename_with_backslash", lambda e: e.update(original_filename="a\\b.pdf")),
            ("filename_dot_dot", lambda e: e.update(original_filename="..")),
            ("filename_dot", lambda e: e.update(original_filename=".")),
            ("filename_null_byte", lambda e: e.update(original_filename="a\x00b.pdf")),
            ("filename_newline", lambda e: e.update(original_filename="a\nb.pdf")),
            ("filename_too_long", lambda e: e.update(original_filename="a" * 252 + ".pdf")),
            ("error_with_null_byte", lambda e: e.update(error="bad\x00text")),
            ("error_with_surrogate", lambda e: e.update(error="bad\ud800text")),
            ("pipeline_version_too_long", lambda e: e.update(pipeline_version="1" * 21)),
            ("created_in_the_future", lambda e: e.update(created_at="2027-01-01T00:00:00Z")),
            ("started_in_the_future", lambda e: e.update(started_at="2027-01-01T00:00:00Z")),
            ("completed_in_the_future", lambda e: e.update(completed_at="2027-01-01T00:00:00Z")),
            (
                "completed_before_started",
                lambda e: e.update(
                    started_at="2026-12-01T10:05:00Z", completed_at="2026-12-01T10:00:00Z"
                ),
            ),
            ("created_not_a_date", lambda e: e.update(created_at="yesterday-ish")),
            ("a_field_missing", lambda e: e.pop("error")),
            ("pipeline_version_missing", lambda e: e.pop("pipeline_version")),
        ]
    )
    def test_a_bad_row_field_is_refused(self, _name: str, change: Change) -> None:
        entry = self.entry()
        change(entry)

        self.assertFalse(check(entry).is_valid())

    @parameterized.expand(
        [
            ("unknown_step", lambda e: e["artifacts"][0].update(step="nope")),
            ("unknown_step_status", lambda e: e["artifacts"][0].update(status="nope")),
            (
                "created_in_the_future",
                lambda e: e["artifacts"][0].update(created_at="2027-01-01T00:00:00Z"),
            ),
            ("step_twice", lambda e: e["artifacts"].append(dict(e["artifacts"][0]))),
            (
                "verification_step_twice",
                lambda e: e.update(verification_results=[VERIFICATION, VERIFICATION]),
            ),
            (
                "verification_rules_not_a_list",
                lambda e: e.update(verification_results=[VERIFICATION | {"failed_rules": "x"}]),
            ),
            (
                "verification_rule_not_an_object",
                lambda e: e.update(verification_results=[VERIFICATION | {"failed_rules": [1]}]),
            ),
            (
                "rule_text_with_null_character",
                lambda e: e.update(
                    verification_results=[VERIFICATION | {"failed_rules": [{"x": "a\x00"}]}]
                ),
            ),
            (
                "rule_key_with_null_character",
                lambda e: e.update(
                    verification_results=[VERIFICATION | {"failed_rules": [{"a\x00": 1}]}]
                ),
            ),
            (
                "rule_nested_text_with_surrogate",
                lambda e: e.update(
                    verification_results=[
                        VERIFICATION | {"failed_rules": [{"x": [{"y": "\ud800"}]}]}
                    ]
                ),
            ),
            (
                "review_item_with_null_character",
                lambda e: e.update(
                    content_check=CONTENT_CHECK | {"manual_review_items": ["a\x00"]}
                ),
            ),
            (
                "review_item_with_surrogate",
                lambda e: e.update(
                    content_check=CONTENT_CHECK | {"manual_review_items": [{"x": "\ud800"}]}
                ),
            ),
            (
                "content_check_items_not_a_list",
                lambda e: e.update(content_check=CONTENT_CHECK | {"manual_review_items": "x"}),
            ),
            (
                "content_check_created_in_the_future",
                lambda e: e.update(
                    content_check=CONTENT_CHECK | {"created_at": "2027-01-01T00:00:00Z"}
                ),
            ),
        ]
    )
    def test_a_bad_step_result_or_content_check_is_refused(
        self, _name: str, change: Change
    ) -> None:
        entry = self.entry()
        change(entry)

        self.assertFalse(check(entry).is_valid())

    def test_good_verification_results_and_content_check_are_valid(self) -> None:
        entry = self.entry() | {
            "verification_results": [VERIFICATION],
            "content_check": CONTENT_CHECK,
        }

        self.assertEqual(check(entry).errors, {})

    @parameterized.expand(
        [
            ("no_original", lambda e: e["files"].update(original=None)),
            ("no_original_key", lambda e: e["files"].pop("original")),
            ("no_final_key", lambda e: e["files"].pop("final")),
            (
                "original_somewhere_else",
                lambda e: e["files"]["original"].update(path="files/../x/original.pdf"),
            ),
            (
                "original_of_another_document",
                lambda e: e["files"]["original"].update(
                    path="files/00000000-0000-0000-0000-000000000000/original.pdf"
                ),
            ),
            ("final_somewhere_else", lambda e: e["files"]["final"].update(path="/etc/passwd")),
            ("hash_not_hex", lambda e: e["files"]["original"].update(sha256="nope")),
            ("negative_size", lambda e: e["files"]["original"].update(size=-1)),
            ("size_not_a_number", lambda e: e["files"]["original"].update(size="big")),
        ]
    )
    def test_a_bad_file_entry_is_refused(self, _name: str, change: Change) -> None:
        entry = self.entry()
        change(entry)

        self.assertFalse(check(entry).is_valid())

    def test_a_result_with_no_final_pdf_is_valid(self) -> None:
        builder = BundleBuilder(self.account, pipeline=PIPELINE)
        entry = builder.add_document(final=None)

        self.assertEqual(check(entry).errors, {})
        self.assertIsNone(check(entry).validated_data[EntryKey.FILES][FileRole.FINAL])


VERIFICATION: dict[str, Any] = {
    "step": "postcheck",
    "is_compliant": False,
    "verapdf_version": "1.28.1",
    "failed_rules": [{"severity": "major"}],
    "created_at": "2026-12-01T10:02:00Z",
}
CONTENT_CHECK: dict[str, Any] = {
    "manual_review_items": [],
    "created_at": "2026-12-01T10:02:30Z",
}

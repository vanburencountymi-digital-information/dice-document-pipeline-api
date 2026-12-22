from datetime import UTC, datetime

from django.test import SimpleTestCase, TestCase
from parameterized import parameterized

from accounts.models import ServiceAccount
from accounts.tests.factories import ServiceAccountFactory
from backfill.export_format import (
    BundleFile,
    BundleManifest,
    BundleVersions,
    EntryKey,
    ExportedResult,
    FileEntryKey,
    FileRole,
    ManifestKey,
    VersionKey,
)
from backfill.serializers import (
    MAX_FILENAME_LENGTH,
    SHA256_HEX,
    ExportFileSerializer,
    ExportManifestSerializer,
    ExportServiceAccountSerializer,
    ExportVersionsSerializer,
    ManifestColumn,
    ManifestRowSerializer,
)
from backfill.tests.factories import ExportableRemediationFactory
from backfill.tests.helpers import use_temporary_storage
from remediation.models import SHA256_HEX_LENGTH, Remediation
from remediation.services.remediation_service import RemediationService
from remediation.tests.factories import (
    RemediationArtifactFactory,
    RemediationScoreFactory,
    VerificationResultFactory,
)

GOOD_HASH = "a" * 64
GOOD_ROW = {
    "sequence": "1",
    "file_source_key": "a/one.pdf",
    "external_attachment_id": "77",
    "content_hash": GOOD_HASH,
}


def serializer_for(**changes: str) -> ManifestRowSerializer:
    serializer = ManifestRowSerializer(data={**GOOD_ROW, **changes})
    serializer.is_valid()
    return serializer


class ManifestRowSerializerTests(SimpleTestCase):
    def test_the_columns_are_the_fields_in_file_order(self) -> None:
        self.assertEqual(list(ManifestRowSerializer().fields), list(ManifestColumn))

    def test_a_good_row_is_valid_and_gives_typed_values(self) -> None:
        serializer = serializer_for()

        self.assertEqual(serializer.errors, {})
        self.assertEqual(
            dict(serializer.validated_data),
            {
                "sequence": 1,
                "file_source_key": "a/one.pdf",
                "external_attachment_id": "77",
                "content_hash": GOOD_HASH,
            },
        )

    def test_the_external_id_and_hash_may_be_empty(self) -> None:
        serializer = serializer_for(external_attachment_id="", content_hash="")

        self.assertEqual(serializer.errors, {})

    @parameterized.expand(
        [
            ("sequence_not_a_number", "sequence", "x", "integer"),
            ("sequence_zero", "sequence", "0", "greater than or equal to 1"),
            ("sequence_negative", "sequence", "-1", "greater than or equal to 1"),
            ("sequence_decimal", "sequence", "1.5", "integer"),
            ("sequence_too_big", "sequence", "2147483648", "less than or equal to"),
            ("sequence_empty", "sequence", "", "integer"),
            ("key_empty", "file_source_key", "", "blank"),
            ("key_not_pdf", "file_source_key", "one.txt", ".pdf"),
            ("key_parent_segment", "file_source_key", "../one.pdf", "relative path"),
            ("key_absolute", "file_source_key", "/etc/one.pdf", "relative path"),
            ("key_double_slash", "file_source_key", "a//one.pdf", "relative path"),
            ("key_backslash", "file_source_key", "a\\one.pdf", "relative path"),
            ("key_control_character", "file_source_key", "a\x07one.pdf", "relative path"),
            ("key_too_long", "file_source_key", f"{'a' * 497}.pdf", "500"),
            ("filename_too_long", "file_source_key", f"a/{'b' * 252}.pdf", "255"),
            ("external_id_too_long", "external_attachment_id", "9" * 65, "64"),
            ("content_hash_not_hex", "content_hash", "z" * 64, "hexadecimal"),
            ("content_hash_too_short", "content_hash", "abc123", "hexadecimal"),
        ]
    )
    def test_refuses_a_bad_value_and_names_the_field(
        self, _name: str, field: str, value: str, expected_word: str
    ) -> None:
        serializer = serializer_for(**{field: value})

        self.assertEqual(list(serializer.errors), [field])
        self.assertIn(expected_word, str(serializer.errors[field]))

    def test_the_key_is_kept_exactly_as_written(self) -> None:
        serializer = serializer_for(file_source_key=" a.pdf")

        self.assertEqual(serializer.validated_data["file_source_key"], " a.pdf")

    def test_the_other_cells_lose_stray_spaces(self) -> None:
        serializer = serializer_for(
            sequence=" 1 ", external_attachment_id=" 77 ", content_hash=f" {GOOD_HASH} "
        )

        self.assertEqual(serializer.errors, {})
        self.assertEqual(serializer.validated_data["sequence"], 1)
        self.assertEqual(serializer.validated_data["external_attachment_id"], "77")
        self.assertEqual(serializer.validated_data["content_hash"], GOOD_HASH)

    def test_the_hash_is_lowercased(self) -> None:
        serializer = serializer_for(content_hash="A" * 64)

        self.assertEqual(serializer.validated_data["content_hash"], "a" * 64)

    def test_a_whole_number_written_with_a_decimal_point_is_accepted(self) -> None:
        # DRF's integer field reads "1.0" as 1. Harmless, and not worth a rule of our own.
        serializer = serializer_for(sequence="1.0")

        self.assertEqual(serializer.validated_data["sequence"], 1)


class LimitsTests(SimpleTestCase):
    def test_the_file_name_limit_is_the_size_of_the_stored_file_name(self) -> None:
        field = Remediation._meta.get_field("original_filename")

        self.assertEqual(MAX_FILENAME_LENGTH, field.max_length)

    def test_the_hash_pattern_is_as_long_as_a_sha256(self) -> None:
        self.assertTrue(SHA256_HEX.fullmatch("a" * SHA256_HEX_LENGTH))
        self.assertFalse(SHA256_HEX.fullmatch("a" * (SHA256_HEX_LENGTH + 1)))


def serialized_entries(
    remediations: list[Remediation], account: ServiceAccount | None = None
) -> list[dict]:
    """The manifest's `remediations` list for these results, each with an original and no final."""
    entry = BundleFile("files/x/original.pdf", "a" * 64, 10)
    account = account or remediations[0].service_account
    manifest = BundleManifest(
        exported_at=datetime(2026, 12, 23, tzinfo=UTC),
        service_account=account,
        versions=BundleVersions(pipeline="1.0.0", opendataloader_pdf="2.6.0", verapdf=[]),
        unfinished_documents_skipped=0,
        remediations=[
            ExportedResult(remediation, {FileRole.ORIGINAL: entry, FileRole.FINAL: None})
            for remediation in remediations
        ],
    )
    return ExportManifestSerializer(manifest).data[ManifestKey.REMEDIATIONS]


class ExportRemediationSerializerTests(TestCase):
    def setUp(self) -> None:
        use_temporary_storage(self)

    def test_only_the_named_fields_are_written(self) -> None:
        # An allowlist: a field added to a model later must not be exported by accident.
        remediation = ExportableRemediationFactory()
        RemediationArtifactFactory(remediation=remediation)
        VerificationResultFactory(remediation=remediation)
        RemediationScoreFactory(remediation=remediation)

        (data,) = serialized_entries([remediation])

        self.assertEqual(
            set(data),
            {
                "id",
                "status",
                "content_hash",
                "original_filename",
                "error",
                "pipeline_version",
                "created_at",
                "started_at",
                "completed_at",
                "artifacts",
                "verification_results",
                "score",
                EntryKey.FILES,
            },
        )
        self.assertEqual(
            data["files"],
            {
                "original": {"path": "files/x/original.pdf", "sha256": "a" * 64, "size": 10},
                "final": None,
            },
        )
        self.assertEqual(set(data["artifacts"][0]), {"step", "status", "error", "created_at"})
        self.assertEqual(
            set(data["verification_results"][0]),
            {"step", "is_compliant", "verapdf_version", "failed_rules", "created_at"},
        )
        self.assertEqual(
            set(data["score"]), {"score", "grade", "manual_review_items", "created_at"}
        )

    def test_a_document_with_no_score_still_has_the_score_key_as_null(self) -> None:
        # The import reads `score` from every entry, so a missing key would break it.
        (data,) = serialized_entries([ExportableRemediationFactory()])

        self.assertIn("score", data)
        self.assertIsNone(data["score"])

    def test_what_the_service_loads_is_all_the_serializer_needs(self) -> None:
        # If the serializer gains a relation the service does not load, this fails instead of
        # the export quietly making a query per document.
        account = ServiceAccountFactory()
        remediation = ExportableRemediationFactory(service_account=account)
        RemediationArtifactFactory(remediation=remediation)
        VerificationResultFactory(remediation=remediation)
        RemediationScoreFactory(remediation=remediation)
        latest = RemediationService().latest_attempts_with_results(account)
        account = ServiceAccount.objects.select_related("organization").get(pk=account.pk)

        with self.assertNumQueries(0):
            serialized_entries(latest, account)


class ExportServiceAccountSerializerTests(TestCase):
    def test_it_names_the_account_and_its_organization(self) -> None:
        account = ServiceAccountFactory()

        data = ExportServiceAccountSerializer(account).data

        self.assertEqual(
            dict(data),
            {"id": account.id, "name": account.name, "organization": account.organization.name},
        )


class BundleNamesMatchSerializersTests(SimpleTestCase):
    """`export_format.py` holds the names the import will read. These fail if a serializer drifts
    from them, so a rename on one side cannot slip through."""

    def test_manifest_keys_are_the_manifest_serializers_fields(self) -> None:
        self.assertEqual(set(ExportManifestSerializer().fields), {key.value for key in ManifestKey})

    def test_version_keys_are_the_versions_serializers_fields(self) -> None:
        self.assertEqual(set(ExportVersionsSerializer().fields), {key.value for key in VersionKey})

    def test_file_entry_keys_are_the_file_serializers_fields(self) -> None:
        self.assertEqual(set(ExportFileSerializer().fields), {key.value for key in FileEntryKey})

    def test_the_files_key_is_the_one_each_entry_gets(self) -> None:
        self.assertEqual(EntryKey.FILES.value, "files")

    def test_the_file_roles_are_original_and_final(self) -> None:
        self.assertEqual({role.value for role in FileRole}, {"original", "final"})

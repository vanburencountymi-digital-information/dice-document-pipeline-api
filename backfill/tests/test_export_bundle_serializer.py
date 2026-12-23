from datetime import UTC, datetime

from django.test import SimpleTestCase, TestCase

from accounts.models import ServiceAccount
from accounts.tests.factories import ServiceAccountFactory
from backfill.bundle.layout import BundleManifestKey, EntryKey, FileEntryKey, FileRole, VersionKey
from backfill.bundle.types import BundleFile, BundleManifest, BundleVersions, ExportedResult
from backfill.serializers.export_bundle_serializer import (
    ExportBundleSerializer,
    ExportFileSerializer,
    ExportServiceAccountSerializer,
    ExportVersionsSerializer,
)
from backfill.tests.factories import ExportableRemediationFactory
from backfill.tests.helpers import use_temporary_storage
from remediation.models import Remediation
from remediation.services.remediation_service import RemediationService
from remediation.tests.factories import (
    RemediationArtifactFactory,
    RemediationContentCheckFactory,
    VerificationResultFactory,
)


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
    return ExportBundleSerializer(manifest).data[BundleManifestKey.REMEDIATIONS]


class ExportRemediationSerializerTests(TestCase):
    def setUp(self) -> None:
        use_temporary_storage(self)

    def test_only_the_named_fields_are_written(self) -> None:
        # An allowlist: a field added to a model later must not be exported by accident.
        remediation = ExportableRemediationFactory()
        RemediationArtifactFactory(remediation=remediation)
        VerificationResultFactory(remediation=remediation)
        RemediationContentCheckFactory(remediation=remediation)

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
                "content_check",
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
        self.assertEqual(set(data["content_check"]), {"manual_review_items", "created_at"})

    def test_a_document_with_no_content_check_still_has_the_key_as_null(self) -> None:
        # The import reads `content_check` from every entry, so a missing key would break it.
        (data,) = serialized_entries([ExportableRemediationFactory()])

        self.assertIn("content_check", data)
        self.assertIsNone(data["content_check"])

    def test_what_the_service_loads_is_all_the_serializer_needs(self) -> None:
        # If the serializer gains a relation the service does not load, this fails instead of
        # the export quietly making a query per document.
        account = ServiceAccountFactory()
        remediation = ExportableRemediationFactory(service_account=account)
        RemediationArtifactFactory(remediation=remediation)
        VerificationResultFactory(remediation=remediation)
        RemediationContentCheckFactory(remediation=remediation)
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
    """`bundle/layout.py` holds the names the import will read. These fail if a serializer drifts
    from them, so a rename on one side cannot slip through."""

    def test_manifest_keys_are_the_manifest_serializers_fields(self) -> None:
        self.assertEqual(
            set(ExportBundleSerializer().fields), {key.value for key in BundleManifestKey}
        )

    def test_version_keys_are_the_versions_serializers_fields(self) -> None:
        self.assertEqual(set(ExportVersionsSerializer().fields), {key.value for key in VersionKey})

    def test_file_entry_keys_are_the_file_serializers_fields(self) -> None:
        self.assertEqual(set(ExportFileSerializer().fields), {key.value for key in FileEntryKey})

    def test_the_files_key_is_the_one_each_entry_gets(self) -> None:
        self.assertEqual(EntryKey.FILES.value, "files")

    def test_the_file_roles_are_original_and_final(self) -> None:
        self.assertEqual({role.value for role in FileRole}, {"original", "final"})

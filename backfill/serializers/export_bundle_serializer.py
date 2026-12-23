"""`manifest.json` as the export writes it (ADR 0047). The import's serializers build on these."""

from rest_framework import serializers

from accounts.models import ServiceAccount
from backfill.bundle.layout import EntryKey
from backfill.bundle.types import BundleFile, BundleManifest, BundleVersions, ExportedResult
from remediation.models import (
    Remediation,
    RemediationArtifact,
    RemediationContentCheck,
    VerificationResult,
)


class ExportServiceAccountSerializer(serializers.ModelSerializer[ServiceAccount]):
    """Who the bundle is for. The import checks the name and organization against the target
    account, not the id: each database gives out its own (ADR 0050)."""

    organization = serializers.CharField(source="organization.name", read_only=True)

    class Meta:
        model = ServiceAccount
        fields = ["id", "name", "organization"]


class ExportArtifactSerializer(serializers.ModelSerializer[RemediationArtifact]):
    """One step's outcome. Its output location is left out: only the original and final PDFs
    are bundled, and the import rebuilds storage paths itself (ADR 0047)."""

    class Meta:
        model = RemediationArtifact
        fields = ["step", "status", "error", "created_at"]


class ExportVerificationResultSerializer(serializers.ModelSerializer[VerificationResult]):
    """One verification result (for example veraPDF's) of an exported document."""

    class Meta:
        model = VerificationResult
        fields = ["step", "is_compliant", "verapdf_version", "failed_rules", "created_at"]


class ExportContentCheckSerializer(serializers.ModelSerializer[RemediationContentCheck]):
    """The content check of an exported document."""

    class Meta:
        model = RemediationContentCheck
        fields = ["manual_review_items", "created_at"]


class ExportFileSerializer(serializers.Serializer[BundleFile]):
    """One PDF in the bundle."""

    path = serializers.CharField()
    sha256 = serializers.CharField()
    size = serializers.IntegerField()


class ExportRemediationSerializer(serializers.ModelSerializer[Remediation]):
    """The remediation part of an exported document. Every field is named: a field added to a
    model later is not exported until it is added here. Callback URLs and storage locations are
    left out. `ExportResultSerializer` adds the PDFs."""

    artifacts = ExportArtifactSerializer(many=True, read_only=True)
    verification_results = ExportVerificationResultSerializer(many=True, read_only=True)
    # A document with no content check has no row; the field then reads as None.
    content_check = ExportContentCheckSerializer(read_only=True)

    class Meta:
        model = Remediation
        fields = [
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
        ]


class ExportResultSerializer(ExportRemediationSerializer):
    """One exported document: the remediation's fields, then its PDFs under `files`."""

    def to_representation(self, instance: ExportedResult) -> dict[str, object]:  # type: ignore[override]
        """Takes: an `ExportedResult`. Returns: the remediation's fields plus its `files`."""
        data = dict(super().to_representation(instance.remediation))
        data[EntryKey.FILES] = {
            role: ExportFileSerializer(file).data if file else None
            for role, file in instance.files.items()
        }
        return data


class ExportVersionsSerializer(serializers.Serializer[BundleVersions]):
    """The versions that produced the results."""

    pipeline = serializers.CharField()
    opendataloader_pdf = serializers.CharField(allow_blank=True)
    verapdf = serializers.ListField(child=serializers.CharField())


class ExportBundleSerializer(serializers.Serializer[BundleManifest]):
    """The whole of `manifest.json`."""

    format_version = serializers.IntegerField()
    exported_at = serializers.DateTimeField()
    service_account = ExportServiceAccountSerializer()
    versions = ExportVersionsSerializer()
    unfinished_documents_skipped = serializers.IntegerField()
    remediations = ExportResultSerializer(many=True)

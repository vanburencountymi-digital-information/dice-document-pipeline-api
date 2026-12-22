import enum
import re

from rest_framework import serializers

from accounts.models import ServiceAccount
from backfill.adapters.base import UNSAFE_KEY_HELP, FileReaderAdapter, FileReadError
from backfill.export_format import (
    BundleFile,
    BundleManifest,
    BundleVersions,
    EntryKey,
    ExportedResult,
)
from backfill.models import BackfillRow
from remediation.models import (
    SHA256_HEX_LENGTH,
    Remediation,
    RemediationArtifact,
    RemediationScore,
    VerificationResult,
)

MAX_FILENAME_LENGTH = 255  # `Remediation.original_filename`
SHA256_HEX = re.compile(rf"[0-9a-fA-F]{{{SHA256_HEX_LENGTH}}}")


class ManifestColumn(enum.StrEnum):
    """The columns of a manifest, in the order they appear in the file (DIC-3168 prints these).
    There is no header row, and every row has all four columns: leave a cell empty if there is
    no value. The names are the `BackfillRow` fields they are stored in."""

    SEQUENCE = "sequence"
    FILE_SOURCE_KEY = "file_source_key"
    EXTERNAL_ATTACHMENT_ID = "external_attachment_id"
    CONTENT_HASH = "content_hash"


class ManifestRowSerializer(serializers.ModelSerializer[BackfillRow]):
    """Checks one manifest row. The sizes come from the `BackfillRow` fields, so a row that
    passes here fits the table."""

    class Meta:
        model = BackfillRow
        fields = list(ManifestColumn)
        extra_kwargs = {
            # Rows are numbered from 1 (the model's field also allows 0).
            ManifestColumn.SEQUENCE: {"min_value": 1},
            # The key is a real path, so it is used as written.
            ManifestColumn.FILE_SOURCE_KEY: {"trim_whitespace": False},
        }

    def validate_file_source_key(self, key: str) -> str:
        """Takes: a manifest key. Returns: it unchanged. Raises `ValidationError` if it is
        unsafe, not a `.pdf`, or its file name is too long to store."""
        try:
            FileReaderAdapter.reject_unsafe_key(key)
        except FileReadError:
            raise serializers.ValidationError(f"Must be {UNSAFE_KEY_HELP}.") from None
        if not key.lower().endswith(".pdf"):
            raise serializers.ValidationError("Must end in .pdf.")
        if len(FileReaderAdapter.filename_for_key(key)) > MAX_FILENAME_LENGTH:
            raise serializers.ValidationError(
                f"The file name must be at most {MAX_FILENAME_LENGTH} characters."
            )
        return key

    def validate_content_hash(self, content_hash: str) -> str:
        """Takes: a hash or empty. Returns: it in lowercase, so comparing with a computed hash
        works whatever case the manifest used. Raises `ValidationError` if it is not a SHA-256."""
        if content_hash and not SHA256_HEX.fullmatch(content_hash):
            raise serializers.ValidationError(
                f"Must be {SHA256_HEX_LENGTH} hexadecimal characters (a SHA-256), or empty."
            )
        return content_hash.lower()


class ExportServiceAccountSerializer(serializers.ModelSerializer[ServiceAccount]):
    """Who the bundle is for. The import checks all three against the target account: an id
    alone can belong to a different account in another database (ADR 0047)."""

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


class ExportScoreSerializer(serializers.ModelSerializer[RemediationScore]):
    """The score of an exported document."""

    class Meta:
        model = RemediationScore
        fields = ["score", "grade", "manual_review_items", "created_at"]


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
    # A document with no score has no row; the field then reads as None.
    score = ExportScoreSerializer(read_only=True)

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
            "score",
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


class ExportManifestSerializer(serializers.Serializer[BundleManifest]):
    """The whole of `manifest.json`."""

    format_version = serializers.IntegerField()
    exported_at = serializers.DateTimeField()
    service_account = ExportServiceAccountSerializer()
    versions = ExportVersionsSerializer()
    unfinished_documents_skipped = serializers.IntegerField()
    remediations = ExportResultSerializer(many=True)

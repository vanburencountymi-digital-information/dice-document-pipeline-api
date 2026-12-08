from django.core.files.uploadedfile import UploadedFile
from rest_framework import serializers

from remediation.models import Remediation, VerificationResult
from remediation.services.remediation_service import build_download_url
from remediation.webhook_client import UnsafeWebhookURLError, check_webhook_url


class RemediationUploadSerializer(serializers.Serializer):
    """Checks the submitted PDF and its options: `force` (always run again), `callback_url`,
    and `dedupe_only` (only return a finished result). `force` and `dedupe_only` can't both be set.
    """

    file = serializers.FileField()
    force = serializers.BooleanField(required=False, default=False)
    # Optional — `document-status`/`download_url` still
    # work regardless, for callers that prefer to poll.
    callback_url = serializers.URLField(required=False, allow_blank=True, default="")
    dedupe_only = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs: dict) -> dict:
        """Takes: the cleaned fields. Returns: them unchanged.

        Raises: ValidationError if `force` and `dedupe_only` are both true.
        """
        if attrs["force"] and attrs["dedupe_only"]:
            raise serializers.ValidationError("force and dedupe_only can't both be true.")
        return attrs

    def validate_callback_url(self, value: str) -> str:
        if value:
            try:
                check_webhook_url(value)
            except UnsafeWebhookURLError as exc:
                raise serializers.ValidationError(str(exc)) from exc
        return value

    def validate_file(self, value: UploadedFile) -> UploadedFile:
        if not value.name or not value.name.lower().endswith(".pdf"):
            raise serializers.ValidationError("file must be a PDF.")
        return value


class VerificationResultSerializer(serializers.ModelSerializer):
    class Meta:
        model = VerificationResult
        fields = ["step", "is_compliant", "verapdf_version", "failed_rules"]
        read_only_fields = fields


class RemediationSerializer(serializers.ModelSerializer):
    document_id = serializers.CharField(source="content_hash", read_only=True)
    verification_results = VerificationResultSerializer(many=True, read_only=True)
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = Remediation
        fields = [
            "id",
            "document_id",
            "original_filename",
            "status",
            "pipeline_version",
            "error",
            "created_at",
            "started_at",
            "completed_at",
            "verification_results",
            "download_url",
        ]
        read_only_fields = [
            "id",
            "original_filename",
            "status",
            "pipeline_version",
            "error",
            "created_at",
            "started_at",
            "completed_at",
            "verification_results",
            "download_url",
        ]

    def get_download_url(self, obj: Remediation) -> str | None:
        # Present whenever final_output_uri is set, not gated on status —
        # a NONCOMPLIANT or ERROR attempt can still have a partially-remediated file worth downloading
        # (ADR 0013/0015).
        return build_download_url(obj) if obj.final_output_uri else None

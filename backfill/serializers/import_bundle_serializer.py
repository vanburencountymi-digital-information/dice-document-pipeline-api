"""Checks `manifest.json` as the import reads it (ADR 0048). The manifest is untrusted, so
every field is checked, not only the ones the import uses.

These build on the export's serializers (`export_bundle_serializer.py`), so the field names, choices
and lengths are the model's own and cannot drift from what the export writes. Tests compare the
two sets of field names. The checks the export did not need are added here.
"""

import re
from datetime import datetime
from typing import Any

from rest_framework import serializers

from backfill.adapters.base import FileReaderAdapter, FileReadError
from backfill.bundle.layout import EntryKey, FileEntryKey, FileRole
from backfill.serializers.export_bundle_serializer import (
    ExportArtifactSerializer,
    ExportFileSerializer,
    ExportRemediationSerializer,
    ExportScoreSerializer,
    ExportVerificationResultSerializer,
)
from backfill.serializers.sha256 import lowercase_sha256
from remediation.models import (
    FINISHED_STATUSES,
    VERSION_MAX_LENGTH,
)

# The key the caller puts the current time under in the serializer's context, so a timestamp
# in the future can be refused (and tests can fix the time).
NOW_CONTEXT_KEY = "now"
# `RemediationScore.score` is "0-100" (its docstring); the column would take up to 32767.
MAX_SCORE = 100
# Text Postgres cannot store in a `jsonb` column (a NUL character), or Python cannot encode as
# UTF-8 (a lone surrogate). `CharField` already refuses both; the JSON fields do not.
UNSTORABLE_TEXT = re.compile("[\x00\ud800-\udfff]")
FILENAME_HELP = (
    "Must be a plain file name: not empty, no '/' or backslash, not '.' or '..', "
    "and no control characters."
)


def _reject_unstorable_text(value: Any) -> None:
    """Takes: a JSON value (any depth). Raises `ValidationError` if a text in it, or a key,
    could not be stored. Checked now so the import never fails halfway through its writes."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str) and UNSTORABLE_TEXT.search(item):
            raise serializers.ValidationError("Must not contain null or surrogate characters.")


def _require_all(fields: list[str], **special: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Takes: the fields an export always writes, and extra options for some of them. Returns:
    `extra_kwargs` that make each one required (a model default would make it optional), and
    keep text as written: `error` is raw exception text and must not be trimmed."""
    options: dict[str, dict[str, Any]] = {name: {"required": True} for name in fields}
    for name, extra in special.items():
        options.setdefault(name, {}).update(extra)
    return options


class NoTimestampsInTheFuture(serializers.Serializer[Any]):
    """Refuses a `created_at`, `started_at` or `completed_at` later than the context's now.
    A date far ahead would make a row the "latest attempt" for ever, beating every real one."""

    def _not_in_future(self, value: datetime | None) -> datetime | None:
        """Takes: a time or None. Returns: it, or raises `ValidationError` if it is after now."""
        if value is not None and value > self.context[NOW_CONTEXT_KEY]:
            raise serializers.ValidationError("Must not be later than now.")
        return value

    def validate_created_at(self, value: datetime) -> datetime:
        """Takes: a time. Returns: it, if it is not later than now."""
        self._not_in_future(value)
        return value

    def validate_started_at(self, value: datetime | None) -> datetime | None:
        """Takes: a time or None. Returns: it, if it is not later than now."""
        return self._not_in_future(value)

    def validate_completed_at(self, value: datetime | None) -> datetime | None:
        """Takes: a time or None. Returns: it, if it is not later than now."""
        return self._not_in_future(value)


class ImportServiceAccountSerializer(serializers.Serializer[Any]):
    """Who the bundle is for: the same three values the export writes."""

    id = serializers.IntegerField()
    name = serializers.CharField(trim_whitespace=False)
    organization = serializers.CharField(trim_whitespace=False)


class ImportVersionsSerializer(serializers.Serializer[Any]):
    """The versions that produced the results. Each is held to the length of the columns it
    ends up in."""

    pipeline = serializers.CharField(max_length=VERSION_MAX_LENGTH)
    opendataloader_pdf = serializers.CharField(allow_blank=True, max_length=VERSION_MAX_LENGTH)
    verapdf = serializers.ListField(child=serializers.CharField(max_length=VERSION_MAX_LENGTH))


class ImportFileSerializer(ExportFileSerializer):
    """One PDF's entry. Its `path` is only compared with the fixed name (see the remediation's
    `validate`); it is never used to find or write anything."""

    size = serializers.IntegerField(min_value=0)

    def validate_sha256(self, value: str) -> str:
        """Takes: a SHA-256 in hex. Returns: it in lowercase."""
        return lowercase_sha256(value)


class ImportFilesSerializer(serializers.Serializer[Any]):
    """A document's PDFs. Both roles must be named; `final` may be null (no final PDF)."""

    original = ImportFileSerializer()
    final = ImportFileSerializer(allow_null=True)


class ImportArtifactSerializer(NoTimestampsInTheFuture, ExportArtifactSerializer):
    """One step's outcome, with a date that is not in the future."""

    created_at = serializers.DateTimeField()

    class Meta(ExportArtifactSerializer.Meta):
        extra_kwargs = _require_all(
            list(ExportArtifactSerializer.Meta.fields), error={"trim_whitespace": False}
        )


class ImportVerificationResultSerializer(
    NoTimestampsInTheFuture, ExportVerificationResultSerializer
):
    created_at = serializers.DateTimeField()
    # A list of objects: the code that shows the rules reads each one as an object.
    failed_rules = serializers.ListField(child=serializers.DictField())

    class Meta(ExportVerificationResultSerializer.Meta):
        extra_kwargs = _require_all(list(ExportVerificationResultSerializer.Meta.fields))

    def validate_failed_rules(self, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Takes: the failed rules. Returns: them, if no text in them is one Postgres cannot
        store in a JSON column (the list-of-objects shape is the field's own check)."""
        _reject_unstorable_text(value)
        return value


class ImportScoreSerializer(NoTimestampsInTheFuture, ExportScoreSerializer):
    """A score, with a date that is not in the future and review items Postgres can store."""

    created_at = serializers.DateTimeField()
    manual_review_items = serializers.ListField()

    class Meta(ExportScoreSerializer.Meta):
        extra_kwargs = _require_all(
            list(ExportScoreSerializer.Meta.fields), score={"max_value": MAX_SCORE}
        )

    def validate_manual_review_items(self, value: list[Any]) -> list[Any]:
        """Takes: the review items. Returns: them, if no text in them is one Postgres cannot
        store in a JSON column."""
        _reject_unstorable_text(value)
        return value


class ImportRemediationSerializer(NoTimestampsInTheFuture, ExportRemediationSerializer):
    """One document of the bundle: its row, step results, verdicts, score and PDFs."""

    id = serializers.UUIDField()
    created_at = serializers.DateTimeField()
    started_at = serializers.DateTimeField(allow_null=True)
    completed_at = serializers.DateTimeField(allow_null=True)
    artifacts = ImportArtifactSerializer(many=True)
    verification_results = ImportVerificationResultSerializer(many=True)
    score = ImportScoreSerializer(allow_null=True)
    files = ImportFilesSerializer()

    class Meta(ExportRemediationSerializer.Meta):
        fields = [*ExportRemediationSerializer.Meta.fields, EntryKey.FILES.value]
        extra_kwargs = _require_all(
            list(ExportRemediationSerializer.Meta.fields),
            error={"trim_whitespace": False},
            original_filename={"allow_blank": False, "trim_whitespace": False},
        )

    def validate_status(self, value: str) -> str:
        """Takes: a status. Returns: it, if the job is finished: an unfinished attempt is never
        in a bundle, and would clash with the one-unfinished-attempt rule if imported."""
        if value not in FINISHED_STATUSES:
            raise serializers.ValidationError("Must be a finished status.")
        return value

    def validate_content_hash(self, value: str) -> str:
        """Takes: a hash. Returns: it in lowercase. Raises `ValidationError` if not a SHA-256."""
        return lowercase_sha256(value)

    def validate_original_filename(self, value: str) -> str:
        """Takes: a file name. Returns: it, if it is safe to use as the last part of a storage
        path. Raises `ValidationError` if not."""
        try:
            FileReaderAdapter.reject_unsafe_key(value)
        except FileReadError:
            raise serializers.ValidationError(FILENAME_HELP) from None
        if "/" in value:
            raise serializers.ValidationError(FILENAME_HELP)
        return value

    def validate_artifacts(self, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Takes: the step results. Returns: them, if no step appears twice."""
        return self._one_per_step(value)

    def validate_verification_results(self, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Takes: the verdicts. Returns: them, if no step appears twice."""
        return self._one_per_step(value)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Takes: the whole entry. Returns: it, if the times are in order and each PDF is at its
        fixed name under this document's id (never a path of the manifest's choosing)."""
        started, completed = attrs["started_at"], attrs["completed_at"]
        if started is not None and completed is not None and completed < started:
            raise serializers.ValidationError({"completed_at": "Must not be before started_at."})
        for role in FileRole:
            entry = attrs[EntryKey.FILES][role]
            expected = role.member_path(attrs["id"])
            if entry is not None and entry[FileEntryKey.PATH] != expected:
                raise serializers.ValidationError(
                    {EntryKey.FILES: f"The {role.value} PDF must be at {expected}."}
                )
        if attrs[EntryKey.FILES][FileRole.ORIGINAL] is None:
            raise serializers.ValidationError({EntryKey.FILES: "The original PDF is required."})
        return attrs

    @staticmethod
    def _one_per_step(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Takes: step results or verdicts. Returns: them, or raises `ValidationError` if two
        are for the same step (the database allows one of each per step)."""
        steps = [result["step"] for result in results]
        if len(steps) != len(set(steps)):
            raise serializers.ValidationError("A step must appear only once.")
        return results


class ImportBundleHeaderSerializer(serializers.Serializer[Any]):
    """Everything in `manifest.json` but the documents, so the account and release can be
    checked, and refused with their own clear message, before any document is looked at."""

    format_version = serializers.IntegerField()
    exported_at = serializers.DateTimeField()
    service_account = ImportServiceAccountSerializer()
    versions = ImportVersionsSerializer()
    unfinished_documents_skipped = serializers.IntegerField(min_value=0)


class ImportBundleSerializer(ImportBundleHeaderSerializer):
    """The whole of `manifest.json`."""

    remediations = ImportRemediationSerializer(many=True)

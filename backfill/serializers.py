import enum
import re

from rest_framework import serializers

from backfill.adapters.base import UNSAFE_KEY_HELP, FileReaderAdapter, FileReadError
from backfill.models import BackfillRow
from remediation.models import SHA256_HEX_LENGTH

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

"""The one rule for a SHA-256 that comes from a file (a manifest CSV or an export zip)."""

from rest_framework import serializers

from remediation.models import SHA256_HEX, SHA256_HEX_LENGTH


def lowercase_sha256(value: str, *, allow_empty: bool = False) -> str:
    """Takes: a SHA-256 in hex, and whether an empty value is allowed. Returns: it in lowercase,
    so it compares equal to a computed one whatever case the file used. Raises `ValidationError`
    if it is not a SHA-256."""
    if allow_empty and not value:
        return value
    if not SHA256_HEX.fullmatch(value):
        ending = ", or empty." if allow_empty else "."
        raise serializers.ValidationError(
            f"Must be {SHA256_HEX_LENGTH} hexadecimal characters (a SHA-256){ending}"
        )
    return value.lower()

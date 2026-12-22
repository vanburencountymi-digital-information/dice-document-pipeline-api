"""What a checked manifest is made of, and the error for one that is not."""

from dataclasses import dataclass


class ManifestError(Exception):
    """The manifest cannot be loaded. The message is plain English, with row numbers."""


@dataclass(frozen=True)
class ManifestRow:
    """A checked row. The fields are the `BackfillRow` fields they are stored in."""

    sequence: int
    file_source_key: str
    external_attachment_id: str
    content_hash: str


@dataclass(frozen=True)
class Manifest:
    """A checked manifest: the file's own SHA-256 (its identity) and its rows in file order."""

    manifest_sha256: str
    rows: tuple[ManifestRow, ...]

"""The format of an export bundle: the names, numbers and shapes shared by whatever writes one
and whatever reads it (ADR 0047).

A bundle is one zip file: `manifest.json` at its top, and each PDF under `files/<remediation id>/`.
The enums below name the keys in the manifest, for the import to read. The serializers that write
the manifest spell the same names as fields, and tests check the two against each other, so a
spelling mistake on either side fails a test, not a run.
"""

import enum
from dataclasses import dataclass
from datetime import datetime

from accounts.models import ServiceAccount
from remediation.models import Remediation

BUNDLE_FORMAT_VERSION = 1
# Only the owner may open a bundle: the PDFs can be sensitive documents.
BUNDLE_FILE_MODE = 0o600
# Added to the output file's name while it is being written.
PARTIAL_SUFFIX = ".partial"


class BundleMember(enum.StrEnum):
    """Names of things in the bundle zip."""

    MANIFEST = "manifest.json"
    FILES_DIR = "files"


class ManifestKey(enum.StrEnum):
    """The keys at the top of `manifest.json`."""

    FORMAT_VERSION = "format_version"
    EXPORTED_AT = "exported_at"
    SERVICE_ACCOUNT = "service_account"
    VERSIONS = "versions"
    UNFINISHED_SKIPPED = "unfinished_documents_skipped"
    REMEDIATIONS = "remediations"


class VersionKey(enum.StrEnum):
    """The keys inside `versions`."""

    PIPELINE = "pipeline"
    OPENDATALOADER_PDF = "opendataloader_pdf"
    VERAPDF = "verapdf"


class EntryKey(enum.StrEnum):
    """Keys of a remediation's entry that are not model fields."""

    FILES = "files"


class FileRole(enum.StrEnum):
    """Which PDF of a result a file entry describes: the keys inside an entry's `files`."""

    ORIGINAL = "original"
    FINAL = "final"

    @property
    def filename(self) -> str:
        """The name the PDF is stored under in the bundle: "original.pdf" or "final.pdf"."""
        return f"{self.value}.pdf"


class FileEntryKey(enum.StrEnum):
    """The keys of one file entry."""

    PATH = "path"
    SHA256 = "sha256"
    SIZE = "size"


@dataclass(frozen=True)
class BundleFile:
    """A PDF written into the bundle: its path inside the zip, SHA-256 and size in bytes.
    The field names are `FileEntryKey`'s values."""

    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class BundleVersions:
    """What produced the results: the release tag, the `opendataloader-pdf` package version,
    and each veraPDF version found on the results."""

    pipeline: str
    opendataloader_pdf: str
    verapdf: list[str]


@dataclass(frozen=True)
class ExportedResult:
    """One document in the bundle: its remediation, and the PDFs copied for it (None for a
    final PDF that does not exist)."""

    remediation: Remediation
    files: dict[FileRole, BundleFile | None]


@dataclass(frozen=True)
class BundleManifest:
    """Everything `manifest.json` says, before it is written. `ExportManifestSerializer` turns
    it into the file's content."""

    exported_at: datetime
    service_account: ServiceAccount
    versions: BundleVersions
    unfinished_documents_skipped: int
    remediations: list[ExportedResult]
    format_version: int = BUNDLE_FORMAT_VERSION

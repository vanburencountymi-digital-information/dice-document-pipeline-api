"""The layout of an export bundle: what is named what, and where (ADR 0047).

A bundle is one zip file: `manifest.json` at its top, and each PDF under `files/<remediation id>/`.
The enums below name the keys in the manifest, for the import to read. The serializers that write
the manifest spell the same names as fields, and tests check the two against each other, so a
spelling mistake on either side fails a test, not a run.
"""

import enum
from uuid import UUID

BUNDLE_FORMAT_VERSION = 2
# Only the owner may open a bundle: the PDFs can be sensitive documents.
BUNDLE_FILE_MODE = 0o600
# Added to the output file's name while it is being written.
PARTIAL_SUFFIX = ".partial"


class BundleMember(enum.StrEnum):
    """Names of things in the bundle zip."""

    MANIFEST = "manifest.json"
    FILES_DIR = "files"


class BundleManifestKey(enum.StrEnum):
    """The keys at the top of `manifest.json`."""

    FORMAT_VERSION = "format_version"
    EXPORTED_AT = "exported_at"
    SERVICE_ACCOUNT = "service_account"
    VERSIONS = "versions"
    UNFINISHED_SKIPPED = "unfinished_documents_skipped"
    REMEDIATIONS = "remediations"


class AccountKey(enum.StrEnum):
    """The keys inside `service_account`: who the bundle is for."""

    ID = "id"
    NAME = "name"
    ORGANIZATION = "organization"


class VersionKey(enum.StrEnum):
    """The keys inside `versions`."""

    PIPELINE = "pipeline"
    OPENDATALOADER_PDF = "opendataloader_pdf"
    VERAPDF = "verapdf"


class EntryKey(enum.StrEnum):
    """Keys of a remediation's entry that hold more than a plain column: its step results,
    verdicts, content check and PDFs. The import takes these out of an entry to build its parts."""

    ARTIFACTS = "artifacts"
    VERIFICATION_RESULTS = "verification_results"
    CONTENT_CHECK = "content_check"
    FILES = "files"


class FileRole(enum.StrEnum):
    """Which PDF of a result a file entry describes: the keys inside an entry's `files`."""

    ORIGINAL = "original"
    FINAL = "final"

    @property
    def filename(self) -> str:
        """The name the PDF is stored under in the bundle: "original.pdf" or "final.pdf"."""
        return f"{self.value}.pdf"

    def member_path(self, remediation_id: UUID | str) -> str:
        """Takes: a remediation's id. Returns: where this PDF sits in the zip. The export writes
        to this name and the import looks only at this name, never at a path the manifest gives."""
        return f"{BundleMember.FILES_DIR}/{remediation_id}/{self.filename}"


class FileEntryKey(enum.StrEnum):
    """The keys of one file entry."""

    PATH = "path"
    SHA256 = "sha256"
    SIZE = "size"

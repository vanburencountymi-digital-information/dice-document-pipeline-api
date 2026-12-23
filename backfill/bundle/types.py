"""The data that moves between the bundle's reader, writer and the code around them: plain
containers, with no behaviour. `layout.py` says where each thing sits in the zip."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from accounts.models import ServiceAccount
from backfill.bundle.layout import BUNDLE_FORMAT_VERSION, FileRole
from remediation.models import Remediation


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
    """Everything `manifest.json` says, before it is written. `ExportBundleSerializer` turns
    it into the file's content."""

    exported_at: datetime
    service_account: ServiceAccount
    versions: BundleVersions
    unfinished_documents_skipped: int
    remediations: list[ExportedResult]
    format_version: int = BUNDLE_FORMAT_VERSION


@dataclass(frozen=True)
class ImportedRemediation:
    """A remediation row as the bundle says it. The fields are the `Remediation` fields they
    are stored in, so the import can build the model from them. Nothing here is saved."""

    id: UUID
    status: str
    content_hash: str
    original_filename: str
    error: str
    pipeline_version: str
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


@dataclass(frozen=True)
class ImportedArtifact:
    """One step's outcome, with the `RemediationArtifact` field names."""

    step: str
    status: str
    error: str
    created_at: datetime


@dataclass(frozen=True)
class ImportedVerificationResult:
    """One verdict, with the `VerificationResult` field names."""

    step: str
    is_compliant: bool
    verapdf_version: str
    failed_rules: list[dict[str, Any]]
    created_at: datetime


@dataclass(frozen=True)
class ImportedContentCheck:
    """A content check, with the `RemediationContentCheck` field names."""

    manual_review_items: list[Any]
    created_at: datetime


@dataclass(frozen=True)
class ImportedResult:
    """One document read from a bundle: its row, step results, verdicts, content check, and the PDFs
    the bundle holds for it (None for a final PDF that does not exist). Every PDF has been
    checked against its SHA-256 and size."""

    remediation: ImportedRemediation
    artifacts: list[ImportedArtifact]
    verification_results: list[ImportedVerificationResult]
    content_check: ImportedContentCheck | None
    files: dict[FileRole, BundleFile | None]

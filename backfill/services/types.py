"""What the import plans and reports (ADR 0048): plain containers, with no behaviour of their
own. `import_bundle_service.py` makes them; the `import_backfilled_remediations_from_zip` command
prints them."""

import enum
from dataclasses import dataclass
from uuid import UUID

from backfill.bundle.types import ImportedResult


class SkipReason(enum.StrEnum):
    """Why a document in the bundle was left alone."""

    HAS_RESULT = "it already has a finished result"
    IN_PROGRESS = "its latest attempt is still queued or running"


@dataclass(frozen=True)
class SkippedDocument:
    """A document in the bundle that was not imported: its content hash, its id in the bundle
    and why."""

    content_hash: str
    remediation_id: UUID
    reason: SkipReason


@dataclass(frozen=True)
class ImportReport:
    """What an import did: how many documents it loaded, the ones it left alone, and how many
    times it had to plan again."""

    imported: int
    skipped: list[SkippedDocument]
    replans: int


@dataclass(frozen=True)
class ImportPlan:
    """What one pass will do: the documents to load and the ones to leave alone."""

    to_import: list[ImportedResult]
    skipped: list[SkippedDocument]

    @property
    def ids(self) -> list[UUID]:
        """The ids of the documents to load, in the bundle's order."""
        return [result.remediation.id for result in self.to_import]

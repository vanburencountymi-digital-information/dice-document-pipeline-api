"""Where a remediation's files sit in storage (ADR 0008). The one place these paths are built:
a normal submit, the pipeline steps and the bulk import all call these, so they cannot drift
apart. They are plain strings, not real folders: not every storage has folders."""

from uuid import UUID

STORAGE_ROOT = "remediations"
# The slot an imported final PDF sits in, where a pipeline step's name would be (ADR 0048).
IMPORTED_STEP = "imported"


def build_original_path(service_account_id: int, content_hash: str, filename: str) -> str:
    """Takes: the account's id, the document's SHA-256 and the upload's filename. Returns: the
    original's path. It does not depend on the attempt, so every attempt on one document shares
    one original (ADR 0014)."""
    return f"{STORAGE_ROOT}/{service_account_id}/{content_hash}/{filename}"


def build_step_output_dir(
    service_account_id: int, content_hash: str, remediation_id: UUID, step: str
) -> str:
    """Takes: the account's id, the document's SHA-256, the attempt's id and a step's name (or
    `IMPORTED_STEP`). Returns: that step's path prefix for the attempt, ending in `/`."""
    return f"{STORAGE_ROOT}/{service_account_id}/{content_hash}/{remediation_id}/{step}/"

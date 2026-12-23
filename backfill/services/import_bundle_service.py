"""Loads an export bundle into this database and storage as finished results (ADR 0048).

The order is the point: the bundle is checked completely (`BundleValidator`, which writes
nothing); the documents to import are planned against the database; the PDFs are copied into
storage; and then all rows go in, in one transaction. If anything fails, the transaction rolls
back and the files this run wrote for finals are deleted, so a failed import leaves nothing
that anything points at.
"""

import dataclasses
import logging
from collections.abc import Callable
from datetime import datetime
from itertools import batched
from typing import IO, Any
from uuid import UUID

from django.core.files.storage import Storage, default_storage
from django.db import IntegrityError, models, transaction

from accounts.models import ServiceAccount
from backfill.adapters.pdf_storage_writer import PdfStorageWriterAdapter, StoredPaths
from backfill.bundle.types import ImportedResult
from backfill.bundle.validator import BundleValidator, ImportBundle
from backfill.bundle.zip_reader import ZipReader, ZipReadError
from backfill.import_errors import ImportConflict, ImportFailed, ImportRefused
from backfill.lock import BackfillLock, BackfillLockLost
from backfill.services.types import ImportPlan, ImportReport, SkippedDocument, SkipReason
from remediation.models import (
    UNFINISHED_STATUSES,
    Remediation,
    RemediationArtifact,
    RemediationContentCheck,
    RemediationSource,
    VerificationResult,
)
from remediation.services.remediation_service import RemediationService

LOGGER = logging.getLogger(__name__)

# How many times a changed plan is made again when asked to (`replan_if_changed`).
MAX_REPLANS = 3
# Ids or rows handled per database call, so one call never carries thousands of values.
DATABASE_BATCH = 1000


class ImportBundleService:
    """Loads one bundle into one service account. See the module docstring."""

    def __init__(
        self,
        *,
        validator: BundleValidator | None = None,
        storage: Storage | None = None,
        remediation_service: RemediationService | None = None,
        now: Callable[[], datetime] | None = None,
        lock_factory: Callable[[], BackfillLock] | None = None,
    ) -> None:
        """Takes, all optional: the bundle checker (default: one using `now`), the storage the
        PDFs are written to, the remediation service, the clock and what makes the backfill
        lock."""
        self._validator = validator or BundleValidator(now=now)
        self._storage = storage or default_storage
        self._remediations = remediation_service or RemediationService()
        self._lock_factory = lock_factory or BackfillLock

    def import_bundle(
        self, file: IO[bytes], service_account: ServiceAccount, *, replan_if_changed: bool = False
    ) -> ImportReport:
        """Takes: the bundle as a seekable binary file, the account to load it into, and whether
        to plan again (up to `MAX_REPLANS` times) if a document gains an attempt while the
        import runs. Returns: what was done.

        Takes the backfill lock (`BackfillLocked` if another run holds it). Raises
        `BundleError` if the bundle is not valid, `ImportRefused` if it cannot be loaded here,
        and `ImportConflict` if a document changed and the plan could not be redone. In every
        case nothing is stored.
        """
        max_replans = MAX_REPLANS if replan_if_changed else 0
        with self._lock_factory() as lock:
            bundle = self._validator.validate(file, service_account)
            replans = 0
            while True:
                plan = self._plan(bundle, service_account)
                try:
                    self._store_pdfs_and_commit_rows(plan, bundle, file, service_account, lock)
                except ImportConflict as conflict:
                    if replans == max_replans:
                        raise self._conflict_to_raise(conflict, replans) from None
                    replans += 1
                else:
                    return ImportReport(
                        imported=len(plan.to_import), skipped=plan.skipped, replans=replans
                    )

    @staticmethod
    def _conflict_to_raise(conflict: ImportConflict, replans: int) -> ImportConflict:
        """Takes: the conflict that ended the import and how many times it planned again.
        Returns: the error to raise."""
        if not replans:
            return conflict
        return ImportConflict(
            f"{conflict} It changed again after {replans} new plan(s), so the import stopped."
        )

    def _plan(self, bundle: ImportBundle, service_account: ServiceAccount) -> ImportPlan:
        """Takes: the checked bundle and the account. Returns: which documents to load and which
        to leave alone (any document that already has an attempt). Raises `ImportRefused` if an
        id in the bundle is already used by another account or another file."""
        self._refuse_id_clashes(bundle.results, service_account)
        latest = self._remediations.latest_attempts_by_hash(service_account)
        to_import: list[ImportedResult] = []
        skipped: list[SkippedDocument] = []
        for result in bundle.results:
            existing = latest.get(result.remediation.content_hash)
            if existing is None:
                to_import.append(result)
                continue
            reason = (
                SkipReason.IN_PROGRESS
                if existing.status in UNFINISHED_STATUSES
                else SkipReason.HAS_RESULT
            )
            skipped.append(
                SkippedDocument(result.remediation.content_hash, result.remediation.id, reason)
            )
        return ImportPlan(to_import=to_import, skipped=skipped)

    @staticmethod
    def _refuse_id_clashes(results: list[ImportedResult], service_account: ServiceAccount) -> None:
        """Takes: the bundle's documents and the account. Returns: nothing. Raises
        `ImportRefused` if one's id is already a row of another account or of another file:
        the id comes from an untrusted file, and it fixes where the final PDF is stored."""
        wanted = {result.remediation.id: result.remediation.content_hash for result in results}
        for ids in batched(wanted, DATABASE_BATCH):
            found = Remediation.objects.filter(pk__in=ids).values_list(
                "id", "service_account_id", "content_hash"
            )
            for remediation_id, account_id, content_hash in found:
                if account_id != service_account.id or content_hash != wanted[remediation_id]:
                    raise ImportRefused(
                        f"Document {remediation_id} in the export zip has the same id as a "
                        "result here that belongs to another service account or another file, "
                        "so nothing was imported."
                    )

    def _store_pdfs_and_commit_rows(
        self,
        plan: ImportPlan,
        bundle: ImportBundle,
        file: IO[bytes],
        service_account: ServiceAccount,
        lock: BackfillLock,
    ) -> None:
        """Takes: the plan, the checked bundle, the bundle file, the account and the held lock.
        Returns: nothing. Writes the PDFs, then the rows. If anything fails, undoes what this
        run wrote and raises."""
        if not plan.to_import:
            return
        storage_adapter = PdfStorageWriterAdapter(self._storage)
        try:
            paths = self._store_all_pdfs(plan, file, service_account, lock, storage_adapter)
            lock.assert_held()
            self._commit(plan, bundle, service_account, paths)
        except BackfillLockLost:
            # Another run may now be writing the same final paths, so deleting them could
            # break that run. A leftover final is harmless: the next import replaces it.
            raise
        # BaseException, not Exception: an interrupt (Ctrl-C) must also remove the finals this
        # run wrote.
        except BaseException:
            self._undo(storage_adapter, plan.ids)
            raise

    @staticmethod
    def _store_all_pdfs(
        plan: ImportPlan,
        file: IO[bytes],
        service_account: ServiceAccount,
        lock: BackfillLock,
        storage_adapter: PdfStorageWriterAdapter,
    ) -> dict[UUID, StoredPaths]:
        """Takes: the plan, the bundle file, the account, the held lock and the storage adapter.
        Returns: where each document's PDFs are. Raises `ImportRefused` if the zip cannot be
        read."""
        paths: dict[UUID, StoredPaths] = {}
        try:
            with ZipReader(file) as archive:
                for result in plan.to_import:
                    lock.assert_held()
                    paths[result.remediation.id] = storage_adapter.store_document(
                        archive, result, service_account.id
                    )
        except ZipReadError as error:
            raise ImportRefused(str(error)) from None
        return paths

    def _commit(
        self,
        plan: ImportPlan,
        bundle: ImportBundle,
        service_account: ServiceAccount,
        paths: dict[UUID, StoredPaths],
    ) -> None:
        """Takes: the plan, the checked bundle, the account and where each PDF was stored.
        Returns: nothing. Inserts every row in one transaction, after locking the account's row
        and checking that nothing in the plan has changed. Raises `ImportConflict` if it has."""
        try:
            with transaction.atomic():
                self._remediations.lock_account(service_account)
                if self._plan(bundle, service_account).ids != plan.ids:
                    raise ImportConflict(
                        "A document was submitted or changed while the import was running, so "
                        "nothing was imported."
                    )
                self._insert(plan.to_import, service_account, paths)
        except IntegrityError as error:
            raise ImportFailed(
                "The database refused the rows (a duplicate id, most likely), so nothing was "
                "imported."
            ) from error

    def _insert(
        self,
        results: list[ImportedResult],
        service_account: ServiceAccount,
        paths: dict[UUID, StoredPaths],
    ) -> None:
        """Takes: the documents, the account and where each PDF was stored. Returns: nothing.
        Inserts the rows, keeping the bundle's dates (see `_bulk_create_keeping_dates`)."""
        remediations: list[Remediation] = []
        artifacts: list[RemediationArtifact] = []
        verification_results: list[VerificationResult] = []
        content_checks: list[RemediationContentCheck] = []
        for result in results:
            remediation_id = result.remediation.id
            remediations.append(
                Remediation(
                    service_account=service_account,
                    source=RemediationSource.BULK_IMPORT,
                    source_pdf_uri=paths[remediation_id].original,
                    final_output_uri=paths[remediation_id].final,
                    **_model_fields(result.remediation),
                )
            )
            artifacts.extend(
                RemediationArtifact(remediation_id=remediation_id, **_model_fields(artifact))
                for artifact in result.artifacts
            )
            verification_results.extend(
                VerificationResult(remediation_id=remediation_id, **_model_fields(verdict))
                for verdict in result.verification_results
            )
            if result.content_check is not None:
                content_checks.append(
                    RemediationContentCheck(
                        remediation_id=remediation_id, **_model_fields(result.content_check)
                    )
                )
        _bulk_create_keeping_dates(Remediation.objects, remediations)
        _bulk_create_keeping_dates(RemediationArtifact.objects, artifacts)
        _bulk_create_keeping_dates(VerificationResult.objects, verification_results)
        _bulk_create_keeping_dates(RemediationContentCheck.objects, content_checks)

    def _undo(self, storage_adapter: PdfStorageWriterAdapter, remediation_ids: list[UUID]) -> None:
        """Takes: the storage adapter and the ids this run meant to insert. Returns: nothing.
        Deletes the finals it wrote, unless a row may already point at them: if the commit might
        have succeeded (or that cannot be told), they stay, since a leftover file is harmless
        and a row with no file is not."""
        written = storage_adapter.written_finals
        if not written:
            return
        if self._rows_may_exist(remediation_ids):
            LOGGER.warning(
                "The import failed but its rows may have been saved; kept %d file(s).",
                len(written),
            )
            return
        storage_adapter.remove_written_finals()

    @staticmethod
    def _rows_may_exist(remediation_ids: list[UUID]) -> bool:
        """Takes: ids. Returns: False only if the database says none of them is a row."""
        try:
            return any(
                Remediation.objects.filter(pk__in=ids).exists()
                for ids in batched(remediation_ids, DATABASE_BATCH)
            )
        except Exception:
            # Cannot tell, so say "yes": keeping a leftover file is safe, deleting one a row
            # points at is not.
            return True


def _model_fields(part: Any) -> dict[str, Any]:
    """Takes: a part of an imported result (`ImportedRemediation`, `ImportedArtifact`, ...).
    Returns: its values by field name. The names are the model's own, so the model can be built
    from them with no field list of its own to keep in step."""
    return {field.name: getattr(part, field.name) for field in dataclasses.fields(part)}


def _bulk_create_keeping_dates[ModelT: models.Model](
    manager: models.Manager[ModelT], rows: list[ModelT]
) -> None:
    """Takes: a model's manager and unsaved rows whose `created_at` is the bundle's. Returns:
    nothing. Inserts them, then puts the bundle's dates back. `created_at` fills itself on
    insert, whatever is given, and a date of "now" on every imported row would count against
    the account's submission limits (ADR 0031)."""
    if not rows:
        return
    # `ModelT` is any model, so the type checker cannot know all four have `created_at`.
    wanted = [row.created_at for row in rows]  # type: ignore[attr-defined]
    manager.bulk_create(rows, batch_size=DATABASE_BATCH)
    for row, created_at in zip(rows, wanted, strict=True):
        row.created_at = created_at  # type: ignore[attr-defined]
    manager.bulk_update(rows, ["created_at"], batch_size=DATABASE_BATCH)

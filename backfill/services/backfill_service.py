import hashlib
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from django.core.files.uploadedfile import UploadedFile
from django.db import models, transaction
from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from accounts.models import ServiceAccount
from backfill.adapters.base import FileReaderAdapter, FileReadError
from backfill.lock import BackfillLock
from backfill.manifest.parse_manifest import parse_manifest
from backfill.manifest.types import Manifest, ManifestError
from backfill.models import BackfillRow, BackfillRowStatus
from remediation.models import Remediation
from remediation.services.remediation_service import RemediationService
from remediation.services.task_queue_service import TaskQueueService
from remediation.tasks import process_remediation

LOGGER = logging.getLogger(__name__)

# Short, fixed reasons stored in `BackfillRow.error` by this service (never raw exception text,
# which can hold paths or endpoints). Unexpected errors are logged in full instead.
HASH_MISMATCH_REASON = "The file does not match the hash in the manifest."
NOT_FINISHED_REASON = "The pipeline did not finish this file."
UNEXPECTED_ERROR_REASON = "Unexpected error ({error_type}). See the log."


class StopReason(models.TextChoices):
    """Why a run ended. The label is the plain-English text the command prints."""

    LIMIT = "limit", "reached the limit"  # took `limit` files and more are waiting
    STOP_AT = "stop_at", "the stop time passed"
    NOTHING_LEFT = "nothing_left", "no files left to try"


@dataclass(frozen=True)
class LoadResult:
    """What `load_manifest` returns. `manifest_already_in_database` is a snapshot taken when
    the load looked: True if rows for this manifest already existed."""

    manifest_sha256: str
    row_count: int
    manifest_already_in_database: bool


@dataclass(frozen=True)
class PreviewResult:
    """What a run would do, for `--dry-run`. `next_files` is (sequence, key) in run order."""

    manifest_sha256: str
    row_count: int
    manifest_already_in_database: bool
    next_files: list[tuple[int, str]]


@dataclass(frozen=True)
class RunResult:
    """What one `run` did: files attempted, how many ended done or failed, and why it stopped."""

    processed: int
    done: int
    failed: int
    stopped_because: StopReason


@dataclass(frozen=True)
class BackfillSummary:
    """Where a manifest stands. `noncompliant` and `errored` are part of `done`: the pipeline
    finished, and the result is what it is."""

    left: int
    done: int
    failed: int
    noncompliant: int
    errored: int


class WorkerBusy(Exception):
    """The task queue has work waiting, so a worker may be running jobs on this database."""

    def __init__(self) -> None:
        super().__init__(
            "The task queue has work waiting, so a worker may be running. "
            "Stop the worker or let it finish, then run again."
        )


class _RowFailed(Exception):
    """This row cannot be processed. The message is a short reason for `BackfillRow.error`."""


class BackfillService:
    """Loads a frozen manifest and works through its files in bounded batches (ADR 0046).

    The `BackfillRow` table is the cursor: a run takes the next rows that are not done, so a
    restart picks up where the last run stopped. Nothing here makes a file's result a second
    time: `get_or_create_from_upload` dedupes by content, and a job a killed run left running
    is finished by the next one (`claim_for_running` accepts running jobs, ADR 0019).

    Assumes nothing else works on this database during a run: no worker (`run_queued_tasks`,
    `db_worker`) and no API submissions. A job that is unfinished when we reach it is taken to
    be a leftover from a killed run and is run here; if a live worker held it, both would run it.
    `run` refuses to start while the task queue has work waiting (`WorkerBusy`); that catches a
    queued job, not a worker already part-way through one, so stop the worker first.
    """

    def __init__(
        self,
        reader: FileReaderAdapter,
        remediation_service: RemediationService | None = None,
        run_pipeline: Callable[[str], None] | None = None,
        now: Callable[[], datetime] | None = None,
        task_queue: TaskQueueService | None = None,
    ) -> None:
        """Takes: how to read a file by key (required: there is no sensible default), and
        optionally the remediation service, the function that runs one job to the end (default:
        `process_remediation` called in this process, so no worker is involved), the clock and
        the task queue (asked whether a worker has work, see `run`)."""
        self._reader = reader
        self._remediations = remediation_service or RemediationService()
        # `.call` runs the task function as a plain call, so no queue or worker is involved.
        self._run_pipeline = run_pipeline or process_remediation.call
        self._now = now or timezone.now
        self._task_queue = task_queue or TaskQueueService()

    def load_manifest(self, path: Path, service_account: ServiceAccount) -> LoadResult:
        """Takes: a manifest CSV and the account its files belong to. Returns: what was loaded.

        All or nothing: the file is checked completely first (`parse_manifest`), then its rows
        are inserted in one transaction. Loading the same file again adds nothing. A manifest
        belongs to one service account, because its rows' results are stored under it.
        Raises `ManifestError` if the file is unreadable, invalid, or already loaded for a
        different account.
        """
        manifest = self._read_manifest(path)

        with transaction.atomic():
            manifest_already_in_database = self._is_loaded(manifest.manifest_sha256)
            if not manifest_already_in_database:
                # `ignore_conflicts` so a second load racing this one inserts nothing instead
                # of failing: the unique constraint on (manifest, sequence) stops duplicates.
                BackfillRow.objects.bulk_create(
                    [
                        BackfillRow(
                            manifest_sha256=manifest.manifest_sha256,
                            service_account=service_account,
                            **asdict(row),
                        )
                        for row in manifest.rows
                    ],
                    ignore_conflicts=True,
                )
            # Checked after the insert so a load that lost a race to another account's load
            # is caught too. Raising rolls this transaction back.
            manifest_belongs_to_another_account = (
                BackfillRow.objects.filter(manifest_sha256=manifest.manifest_sha256)
                .exclude(service_account=service_account)
                .exists()
            )
            if manifest_belongs_to_another_account:
                raise ManifestError(
                    "This manifest was already loaded for a different service account."
                )
        return LoadResult(
            manifest.manifest_sha256, len(manifest.rows), manifest_already_in_database
        )

    def preview(self, path: Path, *, limit: int | None, include_failed: bool) -> PreviewResult:
        """Takes: a manifest CSV, how many files at most (None for all) and whether failed rows
        would be retried. Returns: the files the next run would take. Writes nothing, so it
        works on a manifest that is not loaded yet. Raises `ManifestError` as `load_manifest`
        does for an unreadable or invalid file."""
        manifest = self._read_manifest(path)
        already_loaded = self._is_loaded(manifest.manifest_sha256)
        if already_loaded:
            rows = self.next_rows(
                manifest.manifest_sha256, limit=limit, include_failed=include_failed
            )
            next_files = [(row.sequence, row.file_source_key) for row in rows]
        else:
            # Sorted because a run goes by `sequence`, and the file need not list them in order.
            in_order = sorted(manifest.rows, key=lambda row: row.sequence)
            first = in_order if limit is None else in_order[:limit]
            next_files = [(row.sequence, row.file_source_key) for row in first]
        return PreviewResult(
            manifest.manifest_sha256, len(manifest.rows), already_loaded, next_files
        )

    def next_rows(
        self, manifest_sha256: str, *, limit: int | None, include_failed: bool = False
    ) -> list[BackfillRow]:
        """Takes: a manifest, how many rows (None for all) and whether to retry failed ones.
        Returns: the next rows to try, in `sequence` order."""
        rows = self._rows_to_try(manifest_sha256, include_failed).select_related("service_account")
        return list(rows if limit is None else rows[:limit])

    def process_row(self, row: BackfillRow) -> BackfillRowStatus:
        """Takes: a row. Reads its file, submits it through the normal pipeline, runs it to
        the end and records the outcome on the row. Returns: the status it gave the row
        (`DONE` or `FAILED`). Never raises for a problem with one file:
        that row is marked failed and the caller carries on. A database failure is the one
        exception: the row can't be saved, so the error propagates, the run stops and the row
        stays pending for the next run. Ctrl-C is not caught: the row
        stays as it was, and the next run finishes the job that was left running."""
        try:
            remediation = self._submit(row)
            if not remediation.is_finished:
                self._run_pipeline(str(remediation.pk))
                remediation.refresh_from_db()
            if not remediation.is_finished:
                raise _RowFailed(NOT_FINISHED_REASON)
            self.mark_done(row, remediation)
        except (FileReadError, _RowFailed) as error:
            self.mark_failed(row, str(error))
        except Exception as error:
            LOGGER.exception("backfill row %s (%s) failed", row.pk, row.file_source_key)
            self.mark_failed(row, UNEXPECTED_ERROR_REASON.format(error_type=type(error).__name__))
        return BackfillRowStatus(row.status)

    def mark_done(self, row: BackfillRow, remediation: Remediation) -> None:
        """Takes: a row and its finished result. The only place a row becomes done. The row
        records the result's own `content_hash`, so the two cannot disagree.

        Status and result are written in one save, which the database also requires (a done
        row must have a result). Raises `ValueError` if the result is unfinished or belongs to
        another service account."""
        if not remediation.is_finished:
            raise ValueError(f"Remediation {remediation.pk} is not finished.")
        if remediation.service_account_id != row.service_account_id:
            raise ValueError(f"Remediation {remediation.pk} belongs to another service account.")
        row.status = BackfillRowStatus.DONE
        row.remediation = remediation
        row.content_hash = remediation.content_hash
        row.error = ""
        row.save(update_fields=["status", "remediation", "content_hash", "error", "updated_at"])

    def mark_failed(self, row: BackfillRow, reason: str) -> None:
        """Takes: a row and a short reason. Records the failure; `--retry-failed` tries again."""
        row.status = BackfillRowStatus.FAILED
        row.error = reason
        row.save(update_fields=["status", "error", "updated_at"])

    def run(
        self,
        manifest_sha256: str,
        *,
        limit: int | None,
        stop_at: datetime | None = None,
        include_failed: bool = False,
        before_first_file: Callable[[], None] | None = None,
    ) -> RunResult:
        """Takes: a manifest, how many files at most (None for all), when to stop, whether
        to retry failed rows, and optionally a function to call once before the first file
        (the command waits for the OCR server there). Returns: how the run went.

        `before_first_file` is called only once this run has the lock, the queue is clear and
        there are files to do, so a refused run or an empty one never waits for anything. If it
        raises, nothing is processed and the lock is released.

        Only one run can go at a time: raises `BackfillLocked` if another holds the lock.
        Raises `WorkerBusy` if the task queue has work waiting, before anything is touched.
        The stop time is checked before each file, never during one, so a file that has
        started always finishes. Raises `BackfillLockLost` if the lock session ends, checked
        between files: a lock lost during a file is noticed only after it. The content-hash dedupe
        means a second run never makes a second job, but if it reaches a job this run is still
        working on, both could run that job. The window is small (the lock has to be lost
        during a file) and the result is repeated work, not wrong data.
        """
        done = failed = 0
        stopped = StopReason.NOTHING_LEFT
        with BackfillLock() as lock:
            if self._task_queue.has_ready_tasks():
                raise WorkerBusy
            # Rows are chosen under the lock, so a second run cannot pick the same ones.
            rows = self.next_rows(manifest_sha256, limit=limit, include_failed=include_failed)
            if rows and before_first_file is not None:
                before_first_file()
            for row in rows:
                if stop_at is not None and self._now() >= stop_at:
                    stopped = StopReason.STOP_AT
                    break
                lock.assert_held()
                status = self.process_row(row)
                if status == BackfillRowStatus.DONE:
                    done += 1
                else:
                    failed += 1
            if stopped is StopReason.NOTHING_LEFT and self._rows_remain_after(
                manifest_sha256, include_failed, rows
            ):
                stopped = StopReason.LIMIT
        return RunResult(done + failed, done, failed, stopped)

    def summary(self, manifest_sha256: str) -> BackfillSummary:
        """Takes: a manifest. Returns: a `BackfillSummary`: rows left, done and failed, plus how
        many of the done ones ended noncompliant or in error."""
        finished = Q(status=BackfillRowStatus.DONE)
        counts = BackfillRow.objects.filter(manifest_sha256=manifest_sha256).aggregate(
            left=Count("pk", filter=Q(status=BackfillRowStatus.PENDING)),
            done=Count("pk", filter=finished),
            failed=Count("pk", filter=Q(status=BackfillRowStatus.FAILED)),
            noncompliant=Count(
                "pk", filter=finished & Q(remediation__status=Remediation.JobStatus.NONCOMPLIANT)
            ),
            errored=Count(
                "pk", filter=finished & Q(remediation__status=Remediation.JobStatus.ERROR)
            ),
        )
        return BackfillSummary(**counts)

    def failed_rows(self, manifest_sha256: str) -> list[BackfillRow]:
        """Takes: a manifest. Returns: its failed rows in `sequence` order, each with its reason
        in `error`."""
        return list(
            BackfillRow.objects.filter(
                manifest_sha256=manifest_sha256, status=BackfillRowStatus.FAILED
            ).order_by("sequence")
        )

    @staticmethod
    def _is_loaded(manifest_sha256: str) -> bool:
        """Takes: a manifest. Returns: whether any of its rows are in the database."""
        return BackfillRow.objects.filter(manifest_sha256=manifest_sha256).exists()

    @staticmethod
    def _read_manifest(path: Path) -> Manifest:
        """Takes: a manifest CSV. Returns: it, checked. Raises `ManifestError`."""
        try:
            data = path.read_bytes()
        except OSError:
            raise ManifestError(f"Could not read the manifest file: {path}") from None
        return parse_manifest(data)

    def _rows_remain_after(
        self, manifest_sha256: str, include_failed: bool, taken: list[BackfillRow]
    ) -> bool:
        """Takes: the rows a run took, in order. Returns: whether more rows are still waiting
        beyond the last of them (so the run stopped at its limit, not because it ran out)."""
        if not taken:
            return False
        later = self._rows_to_try(manifest_sha256, include_failed).filter(
            sequence__gt=taken[-1].sequence
        )
        return later.exists()

    def _rows_to_try(self, manifest_sha256: str, include_failed: bool) -> QuerySet[BackfillRow]:
        """Takes: a manifest and whether failed rows count. Returns: the rows a run may take,
        in `sequence` order. `preview` repeats the ordering in memory for a manifest that is not
        loaded yet; a test keeps the two in step."""
        statuses = [BackfillRowStatus.PENDING]
        if include_failed:
            statuses.append(BackfillRowStatus.FAILED)
        return BackfillRow.objects.filter(
            manifest_sha256=manifest_sha256, status__in=statuses
        ).order_by("sequence")

    def _submit(self, row: BackfillRow) -> Remediation:
        """Takes: a row. Returns: its `Remediation` (new, or the existing one for the same
        bytes). Raises `FileReadError` or `_RowFailed`.

        The manifest's hash, if it gave one, is checked before anything is stored: a file that
        changed since the manifest was made would otherwise leave an orphaned job behind. The
        row then records the hash of the job that was stored, not our own earlier read of the
        file, so the two cannot disagree if the file changes between the reads.
        """
        with self._reader.open(row.file_source_key) as handle:
            # `BinaryIO` is typed without `readinto`, but every reader returns a real binary file.
            read_hash = hashlib.file_digest(handle, "sha256").hexdigest()  # type: ignore[arg-type]
            handle.seek(0)
            self._check_manifest_hash(row, read_hash)
            upload = UploadedFile(
                file=handle, name=self._reader.filename_for_key(row.file_source_key)
            )
            remediation, _created = self._remediations.get_or_create_from_upload(
                row.service_account, upload
            )
        # Checked again against the stored job, in case the file changed after the first read.
        self._check_manifest_hash(row, remediation.content_hash)
        return remediation

    def _check_manifest_hash(self, row: BackfillRow, content_hash: str) -> None:
        """Takes: a row and a hash computed from the file. Raises `_RowFailed` if the manifest
        gave a hash for this row and it differs."""
        if row.content_hash and row.content_hash != content_hash:
            raise _RowFailed(HASH_MISMATCH_REASON)

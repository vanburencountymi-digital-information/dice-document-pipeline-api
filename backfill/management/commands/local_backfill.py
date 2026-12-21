"""Runs the local backfill: reads a manifest of PDFs and sends each through the pipeline (ADR 0046).

A run takes the next files that are not done, so running it again carries on where it stopped.
Exit codes: 0 = fine (including "nothing left"), 1 = a file failed or the input was wrong,
2 = another run, or a worker, is using the database.
"""

from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone
from django.utils.translation import ngettext

from accounts.models import ServiceAccount
from backfill.adapters.base import FileReaderAdapter
from backfill.adapters.django_storages import S3Adapter
from backfill.adapters.local_folder import FolderAdapter
from backfill.lock import BackfillLocked, BackfillLockLost
from backfill.manifest import ManifestError
from backfill.models import BackfillRow
from backfill.services.backfill_service import (
    BackfillService,
    BackfillSummary,
    RunResult,
    WorkerBusy,
)
from remediation.hybrid_client import HybridServerNotReady, OpenDataLoaderHybridClient

MAX_FAILURES_LISTED = 20
EXIT_FAILED = 1
EXIT_BUSY = 2


def _count_label(count: int) -> str:
    """Takes: a number. Returns: "1 file" or "N files"."""
    return ngettext("%(count)d file", "%(count)d files", count) % {"count": count}


def resolve_stop_at(text: str, now: datetime, zone: tzinfo) -> datetime:
    """Takes: a clock time "HH:MM", the current time and the zone that clock is in.
    Returns: the next moment that clock shows that time, so "06:30" given at 7 pm means
    tomorrow morning. Raises `CommandError` if the text is not a time."""
    try:
        wanted = datetime.strptime(text, "%H:%M")
    except ValueError:
        raise CommandError(f"--stop-at must be a time like 06:30 (HH:MM), not {text!r}.") from None
    local_now = now.astimezone(zone)
    candidate = local_now.replace(hour=wanted.hour, minute=wanted.minute, second=0, microsecond=0)
    if candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate


class Command(BaseCommand):
    help = "Sends the PDFs listed in a manifest through the pipeline, a batch at a time (ADR 0046)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--manifest", type=Path, required=True, help="The manifest CSV file.")
        parser.add_argument(
            "--service-account",
            type=int,
            required=True,
            help="Id of the account the files belong to.",
        )
        source = parser.add_mutually_exclusive_group(required=True)
        source.add_argument("--folder", type=Path, help="Read the files from this folder.")
        source.add_argument(
            "--s3", action="store_true", help="Read the files from the bucket set in BACKFILL_S3_*."
        )
        parser.add_argument("--limit", help="Process at most this many files in this run.")
        parser.add_argument(
            "--stop-at",
            metavar="HH:MM",
            help="Don't start a new file after this clock time (next occurrence, in BACKFILL_TIME_ZONE).",
        )
        parser.add_argument(
            "--retry-failed", action="store_true", help="Also try files that failed before."
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List the files the next run would take. Changes nothing.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Takes: the parsed options. Checks all of them before anything is loaded, so a typo
        costs nothing, then loads and runs (or previews). Raises `CommandError`; its
        `returncode` is the exit code (see the module docstring)."""
        account = self._service_account(options["service_account"])
        limit = self._limit(options["limit"])
        stop_at = None
        if options["stop_at"]:
            stop_at = resolve_stop_at(options["stop_at"], timezone.now(), self._zone())
        reader = self._reader(options)
        service = BackfillService(reader)
        manifest = options["manifest"]
        include_failed = options["retry_failed"]

        try:
            if options["dry_run"]:
                self._dry_run(service, manifest, limit, include_failed)
                return
            self._run(service, account, manifest, limit, stop_at, include_failed)
        except ManifestError as error:
            raise CommandError(str(error), returncode=EXIT_FAILED) from error
        except (BackfillLocked, BackfillLockLost, WorkerBusy) as error:
            raise CommandError(str(error), returncode=EXIT_BUSY) from error

    def _run(
        self,
        service: BackfillService,
        account: ServiceAccount,
        manifest: Path,
        limit: int | None,
        stop_at: datetime | None,
        include_failed: bool,
    ) -> None:
        """Takes: the service, account, manifest path, limit, stop time and retry flag. Loads
        the manifest, runs one batch and prints the outcome. Raises `CommandError` with exit
        code 1 if any file failed in this run."""
        loaded = service.load_manifest(manifest, account)
        if loaded.manifest_already_in_database:
            self.stdout.write(
                f"Manifest already loaded ({_count_label(loaded.row_count)}). Carrying on."
            )
        else:
            self.stdout.write(f"Manifest loaded: {_count_label(loaded.row_count)}.")
        if stop_at is not None:
            self.stdout.write(f"Will not start a new file after {stop_at:%Y-%m-%d %H:%M %Z}.")

        result = service.run(
            loaded.manifest_sha256,
            limit=limit,
            stop_at=stop_at,
            include_failed=include_failed,
            before_first_file=self._wait_for_ocr,
        )
        self._print_summary(result, service.summary(loaded.manifest_sha256))
        self._print_failures(service.failed_rows(loaded.manifest_sha256))
        if result.failed:
            raise CommandError(
                f"{_count_label(result.failed)} failed in this run (listed above). "
                "Fix the cause, then run again with --retry-failed.",
                returncode=EXIT_FAILED,
            )

    def _dry_run(
        self, service: BackfillService, manifest: Path, limit: int | None, include_failed: bool
    ) -> None:
        """Takes: the service, manifest path, limit and retry flag. Prints the files the next
        run would take. Writes nothing, not even the manifest."""
        preview = service.preview(manifest, limit=limit, include_failed=include_failed)
        loaded_text = "already loaded" if preview.manifest_already_in_database else "not loaded yet"
        self.stdout.write(
            f"Dry run: nothing was changed. The manifest has {_count_label(preview.row_count)} ({loaded_text})."
        )
        self.stdout.write(f"The next run would take {_count_label(len(preview.next_files))}:")
        for sequence, key in preview.next_files:
            self.stdout.write(f"  {sequence}: {key}")

    def _wait_for_ocr(self) -> None:
        """Waits for the OCR server as `run_queued_tasks` does (ADR 0023), only when OCR is on.
        The service calls it after taking the lock and only when files are left, so a refused
        or empty run never waits, and the first file does not hit a cold OCR server and fail.
        Raises `CommandError` (exit 1) if it never comes up."""
        if not (settings.RUN_OCR and settings.OPENDATALOADER_HYBRID_URL):
            return
        self.stdout.write("Waiting for the OCR server to be ready...")
        try:
            OpenDataLoaderHybridClient(settings.OPENDATALOADER_HYBRID_URL).wait_until_ready(
                timeout=settings.OCR_READY_TIMEOUT_SECONDS,
                poll_interval=settings.OCR_READY_POLL_SECONDS,
            )
        except HybridServerNotReady as error:
            raise CommandError(str(error), returncode=EXIT_FAILED) from error

    def _print_summary(self, result: RunResult, summary: BackfillSummary) -> None:
        """Takes: this run's result and the manifest's totals. Prints them in plain English."""
        write = self.stdout.write
        write(
            f"This run: {_count_label(result.processed)} processed ({result.done} done, {result.failed} failed)."
        )
        write(f"It stopped because: {result.stopped_because.label}.")
        write(f"Overall: {summary.done} done, {summary.failed} failed, {summary.left} left.")
        if summary.noncompliant:
            write(
                f"  {summary.noncompliant} of the done files did not meet the accessibility standard."
            )
        if summary.errored:
            write(f"  {summary.errored} of the done files ended in an error.")
        write(f"Pipeline version: {settings.PIPELINE_VERSION}")

    def _print_failures(self, rows: list[BackfillRow]) -> None:
        """Lists every failed file in the manifest with its reason (the first few only, so a
        bad night does not print thousands of lines)."""
        if not rows:
            return
        self.stdout.write("Failed files:")
        for row in rows[:MAX_FAILURES_LISTED]:
            self.stdout.write(f"  {row.sequence}: {row.file_source_key}: {row.error}")
        if len(rows) > MAX_FAILURES_LISTED:
            self.stdout.write(f"  ...and {len(rows) - MAX_FAILURES_LISTED} more.")

    @staticmethod
    def _service_account(account_id: int) -> ServiceAccount:
        """Takes: an id. Returns: that account. Raises `CommandError` if there is none."""
        try:
            return ServiceAccount.objects.get(pk=account_id)
        except ServiceAccount.DoesNotExist:
            raise CommandError(f"There is no service account with id {account_id}.") from None

    @staticmethod
    def _limit(text: str | None) -> int | None:
        """Takes: the `--limit` text. Returns: it as a number, or None for "no limit".
        Raises `CommandError` unless it is a whole number of 1 or more."""
        if text is None:
            return None
        if not text.isdecimal() or int(text) < 1:
            raise CommandError("--limit must be a whole number of 1 or more.")
        return int(text)

    @staticmethod
    def _zone() -> ZoneInfo:
        """Returns: the zone `--stop-at` is read in (`BACKFILL_TIME_ZONE`). Raises
        `CommandError` if the setting is not a zone name."""
        try:
            return ZoneInfo(settings.BACKFILL_TIME_ZONE)
        except (ZoneInfoNotFoundError, ValueError):
            raise CommandError(
                f"BACKFILL_TIME_ZONE ({settings.BACKFILL_TIME_ZONE!r}) is not a time zone name, "
                "for example America/Detroit."
            ) from None

    @staticmethod
    def _reader(options: dict[str, Any]) -> FileReaderAdapter:
        """Takes: the options. Returns: the reader for `--folder` or `--s3`. Raises
        `CommandError` if S3 is chosen but its settings are missing."""
        if options["s3"]:
            try:
                return S3Adapter()
            except ImproperlyConfigured as error:
                raise CommandError(str(error)) from error
        return FolderAdapter(options["folder"])

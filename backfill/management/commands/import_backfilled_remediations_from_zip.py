"""Loads an export zip into this database and storage as finished results (ADR 0048).

Exit codes: 0 = done (including everything skipped), 1 = refused or failed (see the message),
2 = another backfill run is going.
"""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from backfill.bundle.validator import BundleError
from backfill.import_errors import ImportFailed
from backfill.lock import BackfillLocked, BackfillLockLost
from backfill.management.command_helpers import (
    EXIT_BUSY,
    EXIT_REFUSED,
    document_label,
    get_service_account,
)
from backfill.sanitize_text import quoted
from backfill.services.import_bundle_service import ImportBundleService
from backfill.services.types import ImportReport


class Command(BaseCommand):
    help = (
        "Loads a zip made by export_backfilled_remediations_to_zip into this database and storage as "
        "finished results. A document that already has a result here is left alone (ADR 0048)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--service-account",
            type=int,
            required=True,
            help="Id of the account to load the results into. Its name and organization must match the zip.",
        )
        parser.add_argument(
            "--bundle", type=Path, required=True, help="The zip file made by the export."
        )
        parser.add_argument(
            "--replan-if-changed",
            action="store_true",
            help=(
                "If someone submits one of the documents while this runs, work out again what "
                "to load (up to 3 times) instead of stopping."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Takes: the parsed options. Returns: nothing. Raises `CommandError` (its `returncode`
        is the exit code)."""
        account = get_service_account(options["service_account"])
        try:
            bundle = options["bundle"].open("rb")
        except OSError as error:
            raise CommandError(
                f"Cannot read {quoted(str(options['bundle']))}: {error.strerror}.",
                returncode=EXIT_REFUSED,
            ) from error
        with bundle:
            try:
                report = ImportBundleService().import_bundle(
                    bundle, account, replan_if_changed=options["replan_if_changed"]
                )
            except (BundleError, ImportFailed) as error:
                raise CommandError(str(error), returncode=EXIT_REFUSED) from error
            except (BackfillLocked, BackfillLockLost) as error:
                raise CommandError(str(error), returncode=EXIT_BUSY) from error
        self._print_report(report)

    def _print_report(self, report: ImportReport) -> None:
        """Takes: what the import did. Prints how many documents were loaded, any left alone and
        why, and whether it had to plan again."""
        write = self.stdout.write
        write(f"Imported {document_label(report.imported)}.")
        if report.skipped:
            write(f"Left alone: {document_label(len(report.skipped))}")
            for skipped in report.skipped:
                write(f"  {skipped.content_hash}: {skipped.reason}")
        if report.replans:
            write(f"Planned again after documents changed: {report.replans}")

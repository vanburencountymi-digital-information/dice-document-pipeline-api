"""Writes one service account's finished backfill results to a bundle, one zip file (ADR 0047).

Exit codes: 0 = written, 1 = refused (see the message), 2 = another backfill run is going.
"""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from backfill.lock import BackfillLocked, BackfillLockLost
from backfill.management.command_helpers import (
    EXIT_BUSY,
    EXIT_REFUSED,
    document_label,
    get_service_account,
)
from backfill.package_versions import OCR_PACKAGE_NAME, installed_version
from backfill.services.export_service import ExportError, ExportResult, ExportService


class Command(BaseCommand):
    help = (
        "Writes one service account's finished results from this computer's database and "
        "storage into one zip file, for import_backfilled_remediations_from_zip (ADR 0047)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--service-account",
            type=int,
            required=True,
            help="Id of the account whose results to export.",
        )
        parser.add_argument(
            "--output",
            type=Path,
            required=True,
            help="The zip file to create, such as county-a.zip. It must not exist yet.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Takes: the parsed options. Raises `CommandError` (its `returncode` is the exit code)."""
        account = get_service_account(options["service_account"])
        service = ExportService(ocr_package_version=installed_version(OCR_PACKAGE_NAME))
        try:
            result = service.export(account, options["output"])
        except ExportError as error:
            raise CommandError(str(error), returncode=EXIT_REFUSED) from error
        except (BackfillLocked, BackfillLockLost) as error:
            raise CommandError(str(error), returncode=EXIT_BUSY) from error
        self._print_result(result)

    def _print_result(self, result: ExportResult) -> None:
        """Takes: what the export made. Prints how many documents, where, and any left out."""
        write = self.stdout.write
        write(f"Exported {document_label(result.exported)} to {result.output}.")
        if result.skipped_unfinished:
            write(
                f"{document_label(len(result.skipped_unfinished))} were not finished, so they "
                "are not in the bundle:"
            )
            for content_hash, status in result.skipped_unfinished:
                write(f"  {content_hash} ({status})")

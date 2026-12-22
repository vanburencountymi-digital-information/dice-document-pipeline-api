"""Writes one service account's finished backfill results to a bundle, one zip file (ADR 0047).

Exit codes: 0 = written, 1 = refused (see the message), 2 = a `local_backfill` run is going.
"""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils.translation import ngettext

from accounts.models import ServiceAccount
from backfill.lock import BackfillLocked, BackfillLockLost
from backfill.package_versions import OCR_PACKAGE_NAME, installed_version
from backfill.services.export_service import ExportError, ExportResult, ExportService

EXIT_REFUSED = 1
EXIT_BUSY = 2


def _document_label(count: int) -> str:
    """Takes: a number. Returns: "1 document" or "N documents"."""
    return ngettext("%(count)d document", "%(count)d documents", count) % {"count": count}


class Command(BaseCommand):
    help = (
        "Writes one service account's finished results from this computer's database and "
        "storage into one zip file, for import_backfilled_remediations (ADR 0047)."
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
        account = self._get_service_account(options["service_account"])
        service = ExportService(ocr_package_version=installed_version(OCR_PACKAGE_NAME))
        try:
            result = service.export(account, options["output"])
        except ExportError as error:
            raise CommandError(str(error), returncode=EXIT_REFUSED) from error
        except (BackfillLocked, BackfillLockLost) as error:
            raise CommandError(str(error), returncode=EXIT_BUSY) from error
        self._print_result(result)

    @staticmethod
    def _get_service_account(account_id: int) -> ServiceAccount:
        """Takes: an account id. Returns: the account. Raises `CommandError` if there is none."""
        try:
            return ServiceAccount.objects.select_related("organization").get(pk=account_id)
        except ServiceAccount.DoesNotExist:
            raise CommandError(
                f"No service account with id {account_id}.", returncode=EXIT_REFUSED
            ) from None

    def _print_result(self, result: ExportResult) -> None:
        """Takes: what the export made. Prints how many documents, where, and any left out."""
        write = self.stdout.write
        write(f"Exported {_document_label(result.exported)} to {result.output}.")
        if result.skipped_unfinished:
            write(
                f"{_document_label(len(result.skipped_unfinished))} were not finished, so they "
                "are not in the bundle:"
            )
            for content_hash, status in result.skipped_unfinished:
                write(f"  {content_hash} ({status})")

"""Pieces the backfill commands share."""

from django.core.management.base import CommandError
from django.utils.translation import ngettext

from accounts.models import ServiceAccount

# Exit code for input the command refuses (a wrong id, a bad option).
EXIT_REFUSED = 1
# Exit code when another backfill command holds the lock.
EXIT_BUSY = 2


def get_service_account(account_id: int) -> ServiceAccount:
    """Takes: the `--service-account` id. Returns: that account, with its organization loaded.
    Raises `CommandError` (exit code 1) if there is none."""
    try:
        return ServiceAccount.objects.select_related("organization").get(pk=account_id)
    except ServiceAccount.DoesNotExist:
        raise CommandError(
            f"No service account with id {account_id}.", returncode=EXIT_REFUSED
        ) from None


def document_label(count: int) -> str:
    """Takes: a number. Returns: "1 document" or "N documents"."""
    return ngettext("%(count)d document", "%(count)d documents", count) % {"count": count}

from django.db import models

from remediation.models import SHA256_HEX_LENGTH, URI_MAX_LENGTH, Remediation

# The WordPress attachment id in a backfill manifest. Not a hash, so not `SHA256_HEX_LENGTH`.
EXTERNAL_ATTACHMENT_ID_MAX_LENGTH = 64


class BackfillRowStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    DONE = "done", "Done"
    FAILED = "failed", "Failed"


class BackfillRow(models.Model):
    """One file from a frozen local-backfill manifest (ADR 0046). The table is the cursor: a
    run takes the next not-done rows in `sequence` order, so a restart picks up where the last
    run stopped.

    `manifest_sha256` is the SHA-256 of the manifest file, so a changed file is a new manifest and
    never mixes into an old one's rows. `DONE` means the file has a finished `Remediation`
    (including a `NONCOMPLIANT` or `ERROR` one: that is a result, not a failure to run);
    `FAILED` means the file could not be read or processed at all.
    """

    manifest_sha256 = models.CharField(max_length=SHA256_HEX_LENGTH)
    service_account = models.ForeignKey(
        "accounts.ServiceAccount", on_delete=models.PROTECT, related_name="backfill_rows"
    )
    sequence = models.PositiveIntegerField()
    # The manifest's `key` column: where the source reader finds the file. Same limit as
    # `Remediation.source_pdf_uri`.
    file_source_key = models.CharField(max_length=URI_MAX_LENGTH)
    # The WordPress attachment id, so a result can be matched back to its attachment.
    external_attachment_id = models.CharField(
        max_length=EXTERNAL_ATTACHMENT_ID_MAX_LENGTH, blank=True
    )
    # From the manifest (may be empty): if given, the file must match it before anything is
    # stored. When the row is done it holds the finished job's hash, which DIC-3170 compares
    # with the hash WordPress sends.
    content_hash = models.CharField(max_length=SHA256_HEX_LENGTH, blank=True)
    status = models.CharField(
        max_length=20, choices=BackfillRowStatus.choices, default=BackfillRowStatus.PENDING
    )
    # PROTECT, not SET_NULL: a `DONE` row must always point at its result (constraint below).
    remediation = models.ForeignKey(
        Remediation, null=True, blank=True, on_delete=models.PROTECT, related_name="backfill_rows"
    )
    error = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["manifest_sha256", "sequence"]
        indexes = [
            # For picking a manifest's next not-done rows in order.
            models.Index(fields=["manifest_sha256", "status", "sequence"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["manifest_sha256", "sequence"], name="one_backfill_row_per_sequence"
            ),
            # A `DONE` row is skipped by every later run, so one with no result would never be
            # processed and nothing would show it was missing.
            models.CheckConstraint(
                condition=~models.Q(status=BackfillRowStatus.DONE)
                | models.Q(remediation__isnull=False),
                name="done_backfill_row_has_a_remediation",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.manifest_sha256[:8]} #{self.sequence}: {self.file_source_key} ({self.status})"
        )

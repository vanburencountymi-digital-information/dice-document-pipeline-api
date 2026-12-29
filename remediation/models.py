import re
from collections.abc import Iterable
from uuid import uuid4

from django.db import models
from django.db.models.base import ModelBase

from remediation.adapters.verification.severity import SEVERITY_RANK, Severity


class JobStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    RUNNING = "running", "Running"
    COMPLIANT = "compliant", "Compliant"
    NONCOMPLIANT = "noncompliant", "Noncompliant"
    ERROR = "error", "Error"
    SKIPPED = "skipped", "Skipped"


class RemediationSource(models.TextChoices):
    """How an attempt came to exist."""

    API = "api", "API submit"
    # Loaded from an export bundle made on another computer (ADR 0048).
    BULK_IMPORT = "bulk_import", "Bulk import"


# Every status a job can end in — see ADR 0024.
FINISHED_STATUSES = (
    JobStatus.COMPLIANT,
    JobStatus.NONCOMPLIANT,
    JobStatus.ERROR,
    JobStatus.SKIPPED,
)
# Waiting or being worked on. Module level so the database constraint below can use it.
UNFINISHED_STATUSES = (JobStatus.QUEUED, JobStatus.RUNNING)

# One length for every stored file location, and for the sha256 hex digest, so a value that fits
# one table can't be too long for another (other apps store these values too).
URI_MAX_LENGTH = 500
SHA256_HEX_LENGTH = 64
# Room for a model name, a colon and a short hash (ClaudeVisionClient.version).
ALT_TEXT_VERSION_MAX_LENGTH = 150
# A SHA-256 in hex, either case (the stored hash is lowercase).
SHA256_HEX = re.compile(rf"[0-9a-fA-F]{{{SHA256_HEX_LENGTH}}}")
# Longest `original_filename`, and the longest file name a manifest or bundle may give.
FILENAME_MAX_LENGTH = 255
# Longest release or tool version stored (`pipeline_version`, `verapdf_version`), and accepted
# from an export bundle.
VERSION_MAX_LENGTH = 20


class Remediation(models.Model):
    # The module-level names above exist because `Meta` (below) can't see this class's own
    # attributes, and so type annotations can say `JobStatus` (an alias isn't a type).
    # `remediation/services/` imports them. Everything else uses these:
    # `Remediation.JobStatus`, `Remediation.FINISHED_STATUSES`, `Remediation.UNFINISHED_STATUSES`.
    JobStatus = JobStatus
    FINISHED_STATUSES = FINISHED_STATUSES
    UNFINISHED_STATUSES = UNFINISHED_STATUSES

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    service_account = models.ForeignKey(
        "accounts.ServiceAccount", on_delete=models.PROTECT, related_name="remediation_jobs"
    )
    status = models.CharField(max_length=20, choices=JobStatus.choices, default=JobStatus.QUEUED)

    source_pdf_uri = models.CharField(max_length=URI_MAX_LENGTH)
    content_hash = models.CharField(max_length=SHA256_HEX_LENGTH)
    original_filename = models.CharField(max_length=FILENAME_MAX_LENGTH, default="", blank=True)
    error = models.TextField(blank=True)
    final_output_uri = models.CharField(max_length=URI_MAX_LENGTH, blank=True, default="")
    # `settings.PIPELINE_VERSION` at creation time (ADR 0012) — the git tag this attempt's
    # pipeline logic actually ran under. Lets a retry decide whether a NONCOMPLIANT or ERROR
    # attempt is worth re-running: see `PipelineConfig.retry_floor_version` and ADR 0014.
    pipeline_version = models.CharField(max_length=VERSION_MAX_LENGTH, blank=True)
    source = models.CharField(
        max_length=20, choices=RemediationSource.choices, default=RemediationSource.API
    )

    created_at = models.DateTimeField(auto_now_add=True)
    # When this attempt was last queued *again* because its task looked lost (see
    # `RemediationService.claim_enqueue`); None if it never was.
    last_enqueued_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["service_account", "content_hash"]),
            # For counting an account's recent submissions (ADR 0031).
            models.Index(fields=["service_account", "created_at"]),
        ]
        constraints = [
            # A document can't have two unfinished attempts at once, even if the same file
            # arrives twice at the same moment (or is forced while still running).
            models.UniqueConstraint(
                fields=["service_account", "content_hash"],
                condition=models.Q(status__in=UNFINISHED_STATUSES),
                name="one_unfinished_attempt_per_document",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.service_account}: {self.source_pdf_uri} ({self.status})"

    @property
    def is_finished(self) -> bool:
        """True once the pipeline is done with this job, whatever the outcome (ADR 0024)."""
        return self.status in FINISHED_STATUSES

    @property
    def processing_seconds(self) -> float | None:
        if self.started_at and self.completed_at:
            return (self.completed_at - self.started_at).total_seconds()
        return None


class RemediationArtifact(models.Model):
    """Per-step outcome + output lineage for one `Remediation` attempt.

    One row per step actually reached (ADR 0003) — `Remediation.source_pdf_uri` stays the
    single immutable input; each step's `output_uri` is the file it handed to the next step.
    """

    class Step(models.TextChoices):
        PRECHECK = "precheck", "Precheck"
        PAGE_ORIENTATION = "page_orientation", "Page orientation"
        OCR = "ocr", "OCR"
        FONT_REPAIR = "font_repair", "Font repair"
        FINALIZE_METADATA = "finalize_metadata", "Finalize metadata"
        LINK_TAG = "link_tag", "Link tag"
        ALT_TEXT = "alt_text", "Alt text"
        CONTENT_CHECK = "content_check", "Content check"
        POSTCHECK = "postcheck", "Postcheck"

    class StepStatus(models.TextChoices):
        COMPLETED = "completed", "Completed"
        SKIPPED = "skipped", "Skipped"
        FAILED = "failed", "Failed"

    remediation = models.ForeignKey(Remediation, on_delete=models.CASCADE, related_name="artifacts")
    step = models.CharField(max_length=20, choices=Step.choices)
    status = models.CharField(max_length=20, choices=StepStatus.choices)
    output_uri = models.CharField(max_length=URI_MAX_LENGTH, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(fields=["remediation", "step"], name="one_artifact_per_step")
        ]

    def __str__(self) -> str:
        return f"{self.remediation_id}: {self.step} ({self.status})"


class VerificationResult(models.Model):
    """Persisted veraPDF verdict for one remediation/step."""

    remediation = models.ForeignKey(
        Remediation, on_delete=models.CASCADE, related_name="verification_results"
    )
    step = models.CharField(max_length=20, choices=RemediationArtifact.Step.choices)
    is_compliant = models.BooleanField()
    # The exact veraPDF version that produced this result (from the report's own
    # `buildInformation` block, not hardcoded) — kept per-row since `severity.py`'s
    # classification table is reviewed against one version at a time
    # (`BUILT_AGAINST_VERAPDF_VERSION`); this is how an old row stays traceable to what
    # actually ran even after that table moves on to a newer version.
    verapdf_version = models.CharField(max_length=VERSION_MAX_LENGTH, blank=True)
    # List of `remediation.verification_types.FailedRuleDict` dicts (simplify_vera_printouts) —
    # replaces the raw veraPDF XML report that used to be dumped verbatim into
    # `Remediation.error`. `severity` inside each dict is a `Severity.value` string (JSON has
    # no enum type); every place that produces or reads it goes through `Severity`.
    failed_rules = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["remediation", "step"], name="one_verification_result_per_step"
            )
        ]

    def __str__(self) -> str:
        return f"{self.remediation_id}: {self.step} ({self.is_compliant})"

    @property
    def worst_severity(self) -> Severity | None:
        """The worst `Severity` across `failed_rules`, or `None` if there are none (e.g. a
        compliant result). CRITICAL outranks MAJOR outranks MINOR outranks UNCLASSIFIED.
        """
        present = {rule["severity"] for rule in self.failed_rules}
        for severity in SEVERITY_RANK:
            if severity.value in present:
                return severity
        return None


class PipelineConfig(models.Model):
    """Singleton admin-editable config (ADR 0012) — always the single row `pk=1`, enforced by
    `save()` below and by `PipelineConfigAdmin.has_add_permission` (`remediation/admin.py`)
    refusing a second row once one exists.

    `retry_floor_version` gates ADR 0014's auto-retry: resubmitting a `NONCOMPLIANT` or
    `ERROR` `Remediation` whose `pipeline_version` is strictly older than this triggers a fresh attempt. Left blank
    by default so nothing auto-retries until someone deliberately raises it in admin.
    """

    retry_floor_version = models.CharField(max_length=20, blank=True, default="")

    def __str__(self) -> str:
        return f"Pipeline config (retry floor: {self.retry_floor_version or 'none'})"

    def save(
        self,
        *,
        force_insert: bool | tuple[ModelBase, ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        self.pk = 1
        super().save(
            force_insert=force_insert,
            force_update=force_update,
            using=using,
            update_fields=update_fields,
        )


class RemediationCallback(models.Model):
    """Registers a callback url to a Remediation attempt to notify callers
    when the job is finished. Any number of callers.
    """

    remediation = models.ForeignKey(Remediation, on_delete=models.CASCADE, related_name="callbacks")
    callback_url = models.URLField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["remediation", "callback_url"], name="one_callback_per_url_per_remediation"
            )
        ]

    def __str__(self) -> str:
        return f"{self.remediation_id}: {self.callback_url}"


class RemediationContentCheck(models.Model):
    """What the content check asks a person to review. One row per successful check, even
    with nothing to review; a failed check leaves no row here (see the CONTENT_CHECK
    RemediationArtifact instead).
    """

    remediation = models.OneToOneField(
        Remediation, on_delete=models.CASCADE, related_name="content_check"
    )
    manual_review_items = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.remediation_id}: {len(self.manual_review_items)} to review"


class CachedAltText(models.Model):
    """The alt text the client gave for one image, reused when the same account sends
    that image again (ADR 0054). Each account's rows are its own.
    """

    service_account = models.ForeignKey(
        "accounts.ServiceAccount", on_delete=models.CASCADE, related_name="cached_alt_texts"
    )
    image_hash = models.CharField(max_length=SHA256_HEX_LENGTH)
    # Changes with the model or the prompt, so old text stops being used.
    client_version = models.CharField(max_length=ALT_TEXT_VERSION_MAX_LENGTH)
    # Empty only when `is_decorative`, which has no default: every row has to say.
    alt_text = models.TextField(blank=True)
    is_decorative = models.BooleanField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["service_account", "image_hash", "client_version"],
                name="one_cached_alt_text_per_image",
            ),
            models.CheckConstraint(
                condition=models.Q(is_decorative=True, alt_text="")
                | (models.Q(is_decorative=False) & ~models.Q(alt_text="")),
                name="cached_alt_text_or_decorative",
            ),
        ]

    def __str__(self) -> str:
        return "(decorative)" if self.is_decorative else self.alt_text

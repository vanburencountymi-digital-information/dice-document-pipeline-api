import logging
import time
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.tasks import task
from django.utils import timezone

from common.db import drop_connection_if_safe
from remediation.models import Remediation, RemediationCallback
from remediation.serializers.remediation_serializers import VerificationResultSerializer
from remediation.services.artifact_service import (
    AltTextService,
    ContentCheckService,
    FontRepairService,
    LinkService,
    MetadataService,
    OCRService,
    PageOrientationService,
)
from remediation.services.noncompliant_report_service import NoncompliantReportService
from remediation.services.remediation_service import RemediationService, build_download_url
from remediation.services.verification_service import (
    AlreadyCompliant,
    NotCompliant,
    PostCheckService,
    PostCheckUnavailable,
    PrecheckService,
)
from remediation.webhook_client import WebhookClient, WebhookDeliveryError

# ContentCheckService is non-blocking — placed last before
# PostCheckService so it checks the same file veraPDF is about to validate. If
# PrecheckService raises AlreadyCompliant, the loop exits before this ever runs.
PIPELINE_STEPS = [
    PrecheckService,
    PageOrientationService,
    OCRService,
    FontRepairService,
    MetadataService,
    LinkService,
    AltTextService,
    ContentCheckService,
    PostCheckService,
]

LOGGER = logging.getLogger(__name__)


@task()
def send_webhook_notification(callback_id: str, attempt: int = 1) -> None:
    """Delivers one webhook subscriber's notification for its `Remediation` (ADR 0015).

    Keyed by `RemediationCallback.id`, not `remediation_id` — each subscriber on the same
    attempt retries independently of any others registered on it.

    The payload's `pipeline_version` and `verification_results` use the same values and shape
    as the API's `RemediationSerializer` (`verification_results` through the same
    `VerificationResultSerializer`), so a webhook and a `document-status` poll can't describe
    the same attempt differently.

    `ImmediateBackend` (the test backend) doesn't support `run_after` at all —
    `Task.using(run_after=...)` validates eagerly and raises `InvalidTask` the moment it's
    constructed, not when enqueued — so this checks `supports_defer` before attaching one.
    Under `ImmediateBackend` retries happen back-to-back with no real delay; the default
    `DatabaseBackend` (ADR 0020) holds each retry until its backoff has passed.
    """
    callback = RemediationCallback.objects.select_related("remediation__service_account").get(
        pk=callback_id
    )
    remediation = callback.remediation

    payload: dict[str, Any] = {
        "remediation_id": str(remediation.id),
        "document_id": remediation.content_hash,
        "status": remediation.status,
        "pipeline_version": remediation.pipeline_version,
        "verification_results": VerificationResultSerializer(
            remediation.verification_results.all(), many=True
        ).data,
    }
    if remediation.final_output_uri:
        payload["download_url"] = build_download_url(remediation)
    if remediation.status in (Remediation.JobStatus.NONCOMPLIANT, Remediation.JobStatus.ERROR):
        payload["error"] = remediation.error

    try:
        WebhookClient().notify(
            callback.callback_url,
            secret=remediation.service_account.webhook_secret,
            payload=payload,
        )
    except WebhookDeliveryError:
        LOGGER.exception("callback %s: webhook delivery failed (attempt %s)", callback_id, attempt)
        if attempt >= settings.MAX_WEBHOOK_ATTEMPTS:
            raise
        retry_task = send_webhook_notification
        if send_webhook_notification.get_backend().supports_defer:
            delay = settings.WEBHOOK_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
            retry_task = retry_task.using(run_after=timezone.now() + timedelta(seconds=delay))
        retry_task.enqueue(callback_id, attempt=attempt + 1)


@task()
def process_remediation(remediation_id: str) -> None:
    """Runs a `Remediation` job to completion, per ADR 0003's pipeline shape (amended by
    ADR 0013).

    Each step in `PIPELINE_STEPS` catches its own exceptions, records them on its own `RemediationArtifact`,
    and returns the input `pdf_uri` unchanged, so the pipeline always reaches `PostCheckService`.

    Jobs are ended early if precheck marks `AlreadyCompliant`.

    Every terminal branch records `final_output_uri` (ADR 0015) — success or failure alike,
    since a partially remediated document is still worth serving (ADR 0013). `finally`
    (not a line after the try/except/else, since the generic `except Exception` branch
    re-raises) enqueues `send_webhook_notification` for every `RemediationCallback`
    registered on this attempt, once the row's final status is already committed.
    """
    service = RemediationService()
    remediation = service.get(remediation_id)
    # A redelivered task for an already-finished attempt (ADR 0019) — returning before the
    # try/finally below keeps timestamps intact and doesn't re-send every webhook. Retries
    # are unaffected: they always create a new `Remediation` row (ADR 0014). `claim_for_running`
    # does the check and the write in one statement, so a task that finishes in between
    # can't be overwritten.
    if not service.claim_for_running(remediation):
        LOGGER.info("remediation %s: already finished, skipping redelivered task", remediation_id)
        return
    pdf_uri = remediation.source_pdf_uri
    LOGGER.info(
        "remediation %s: starting pipeline (%s)", remediation_id, remediation.original_filename
    )
    job_start = time.monotonic()
    try:
        for step_service_cls in PIPELINE_STEPS:
            # Start each step on a fresh DB connection: the previous step (OCR) can run long
            # enough for the database to close an idle one. Removing this brings back
            # "terminating connection due to administrator command" (DIC-2416).
            drop_connection_if_safe()
            # call the service name as a class
            step_service = step_service_cls()

            if step_service.is_disabled():
                step_service.record_skip(remediation)
                LOGGER.info(
                    "remediation %s: skipping %s (disabled)", remediation_id, step_service.step
                )
                continue

            LOGGER.info("remediation %s: starting %s", remediation_id, step_service.step)
            step_start = time.monotonic()
            pdf_uri = step_service.run(remediation, pdf_uri=pdf_uri)
            LOGGER.info(
                "remediation %s: finished %s in %.1fs",
                remediation_id,
                step_service.step,
                time.monotonic() - step_start,
            )

    except AlreadyCompliant:
        LOGGER.info("remediation %s: already compliant", remediation_id)
        service.mark_compliant(remediation, final_output_uri=remediation.source_pdf_uri)

    except NotCompliant as exc:
        LOGGER.info("remediation %s: postcheck did not pass", remediation_id)
        service.mark_noncompliant(remediation, f"postcheck: {exc}", final_output_uri=pdf_uri)
        NoncompliantReportService().report(remediation, exc.failed_rules)

    except PostCheckUnavailable as exc:
        LOGGER.info("remediation %s: postcheck could not run", remediation_id)
        service.mark_error(remediation, f"postcheck: {exc}", final_output_uri=pdf_uri)

    except Exception as exc:
        LOGGER.exception("remediation %s: pipeline step raised", remediation_id)
        service.mark_error(remediation, str(exc), final_output_uri=pdf_uri)
        raise

    else:
        LOGGER.info(
            "remediation %s: pipeline complete in %.1fs",
            remediation_id,
            time.monotonic() - job_start,
        )
        if PostCheckService().is_disabled():
            service.mark_skipped(remediation, final_output_uri=pdf_uri)
        else:
            service.mark_compliant(remediation, final_output_uri=pdf_uri)

    finally:
        for callback_id in remediation.callbacks.values_list("id", flat=True):
            send_webhook_notification.enqueue(str(callback_id))

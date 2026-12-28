from __future__ import annotations

import json
import tempfile
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.tasks import TaskResultStatus
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from django_tasks_db.models import DBTaskResult
from parameterized import parameterized

from remediation.adapters.base import AdapterError, VerificationOutcome
from remediation.adapters.verification.severity import Severity
from remediation.models import Remediation, RemediationArtifact
from remediation.serializers.remediation_serializers import RemediationSerializer
from remediation.services.artifact_service import OCRService, PageOrientationService
from remediation.services.verification_service import PrecheckService
from remediation.tasks import (
    PIPELINE_STEPS,
    process_remediation,
    send_webhook_notification,
)
from remediation.tests.factories import (
    FailedRuleFactory,
    RemediationArtifactFactory,
    RemediationCallbackFactory,
    RemediationFactory,
    VerificationResultFactory,
)
from remediation.tests.helpers import fake_adapter_output, write_fake_pdf
from remediation.verification_types import FailedRule
from remediation.webhook_client import WebhookDeliveryError


@override_settings(
    TASKS={"default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}},
    MEDIA_ROOT=tempfile.mkdtemp(),
)
class ProcessRemediationTaskTests(TestCase):
    @override_settings(
        RUN_PRECHECK=False,
        RUN_PAGE_ORIENTATION=False,
        RUN_OCR=False,
        RUN_FONT_REPAIR=False,
        RUN_FINALIZE_METADATA=False,
        RUN_LINK_TAG=False,
        RUN_ALT_TEXT=False,
        RUN_CONTENT_CHECK=False,
        RUN_POSTCHECK=False,
    )
    def test_marks_skipped_when_all_steps_disabled(self) -> None:
        """No postcheck means no verdict, so the job isn't claimed compliant (ADR 0024)."""
        remediation = RemediationFactory()

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, Remediation.JobStatus.SKIPPED)
        self.assertIsNotNone(remediation.started_at)
        self.assertIsNotNone(remediation.completed_at)
        self.assertEqual(remediation.final_output_uri, remediation.source_pdf_uri)
        self.assertEqual(
            set(remediation.artifacts.values_list("step", "status")),
            {
                (RemediationArtifact.Step.PRECHECK, RemediationArtifact.StepStatus.SKIPPED),
                (
                    RemediationArtifact.Step.PAGE_ORIENTATION,
                    RemediationArtifact.StepStatus.SKIPPED,
                ),
                (RemediationArtifact.Step.OCR, RemediationArtifact.StepStatus.SKIPPED),
                (RemediationArtifact.Step.FONT_REPAIR, RemediationArtifact.StepStatus.SKIPPED),
                (
                    RemediationArtifact.Step.FINALIZE_METADATA,
                    RemediationArtifact.StepStatus.SKIPPED,
                ),
                (RemediationArtifact.Step.LINK_TAG, RemediationArtifact.StepStatus.SKIPPED),
                (RemediationArtifact.Step.ALT_TEXT, RemediationArtifact.StepStatus.SKIPPED),
                (RemediationArtifact.Step.CONTENT_CHECK, RemediationArtifact.StepStatus.SKIPPED),
                (RemediationArtifact.Step.POSTCHECK, RemediationArtifact.StepStatus.SKIPPED),
            },
        )

    def test_pages_are_turned_after_precheck_and_before_ocr(self) -> None:
        first_three = PIPELINE_STEPS[:3]

        self.assertEqual(first_three, [PrecheckService, PageOrientationService, OCRService])

    def test_raises_for_unknown_remediation(self) -> None:
        result = process_remediation.enqueue("00000000-0000-0000-0000-000000000000")

        self.assertEqual(result.status, TaskResultStatus.FAILED)

    @override_settings(
        RUN_PRECHECK=True,
        RUN_PAGE_ORIENTATION=False,
        RUN_OCR=False,
        RUN_FONT_REPAIR=False,
        RUN_FINALIZE_METADATA=False,
        RUN_LINK_TAG=False,
        RUN_ALT_TEXT=False,
        RUN_CONTENT_CHECK=False,
        RUN_POSTCHECK=True,
    )
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    def test_completes_immediately_when_already_compliant(self, mock_adapter_cls) -> None:
        mock_adapter_cls.return_value.validate.return_value = VerificationOutcome(
            is_compliant=True, failed_rules=[], verapdf_version="1.30.2"
        )
        remediation = RemediationFactory(with_stored_file=True)

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, Remediation.JobStatus.COMPLIANT)
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.PRECHECK,
                status=RemediationArtifact.StepStatus.COMPLETED,
            ).exists()
        )
        self.assertFalse(remediation.artifacts.filter(step=RemediationArtifact.Step.OCR).exists())
        self.assertFalse(
            remediation.artifacts.filter(step=RemediationArtifact.Step.POSTCHECK).exists()
        )

    @override_settings(
        RUN_PRECHECK=True,
        RUN_PAGE_ORIENTATION=False,
        RUN_OCR=False,
        RUN_FONT_REPAIR=False,
        RUN_FINALIZE_METADATA=False,
        RUN_LINK_TAG=False,
        RUN_ALT_TEXT=False,
        RUN_CONTENT_CHECK=False,
        RUN_POSTCHECK=True,
    )
    @patch("remediation.tasks.NoncompliantReportService", autospec=True)
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    def test_marks_noncompliant_when_postcheck_still_noncompliant(
        self, mock_adapter_cls, mock_report
    ) -> None:
        failed_rule = FailedRule(
            clause="7.1",
            test_number="11",
            description="StructTreeRoot missing",
            failed_checks=1,
            severity=Severity.CRITICAL,
        )
        mock_adapter_cls.return_value.validate.return_value = VerificationOutcome(
            is_compliant=False, failed_rules=[failed_rule], verapdf_version="1.30.2"
        )
        remediation = RemediationFactory(with_stored_file=True)

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, Remediation.JobStatus.NONCOMPLIANT)
        self.assertEqual(
            remediation.error,
            "postcheck: 1 rules failed, 1 checks\n"
            "  - CRITICAL     7.1 StructTreeRoot missing (1 checks)",
        )
        self.assertEqual(remediation.final_output_uri, remediation.source_pdf_uri)
        mock_report.return_value.report.assert_called_once()
        reported_remediation, reported_rules = mock_report.return_value.report.call_args.args
        self.assertEqual(reported_remediation.id, remediation.id)
        self.assertEqual(reported_rules, [failed_rule])
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.PRECHECK,
                status=RemediationArtifact.StepStatus.COMPLETED,
            ).exists()
        )
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.POSTCHECK,
                status=RemediationArtifact.StepStatus.COMPLETED,
            ).exists()
        )

    @override_settings(
        RUN_PRECHECK=True,
        RUN_OCR=True,
        RUN_FONT_REPAIR=False,
        RUN_FINALIZE_METADATA=False,
        RUN_LINK_TAG=False,
        RUN_ALT_TEXT=False,
        RUN_CONTENT_CHECK=False,
        RUN_POSTCHECK=True,
    )
    @patch("remediation.services.artifact_service.OpenDataLoaderAdapter", autospec=True)
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    def test_runs_ocr_between_precheck_and_postcheck_when_enabled(
        self, mock_vera_cls, mock_ocr_cls
    ) -> None:
        mock_vera_cls.return_value.validate.side_effect = [
            VerificationOutcome(is_compliant=False, failed_rules=[], verapdf_version="1.30.2"),
            VerificationOutcome(is_compliant=True, failed_rules=[], verapdf_version="1.30.2"),
        ]
        remediation = RemediationFactory(with_stored_file=True)
        mock_ocr_cls.return_value.extract.side_effect = fake_adapter_output(filename="test.pdf")

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, Remediation.JobStatus.COMPLIANT)
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.OCR,
                status=RemediationArtifact.StepStatus.COMPLETED,
            ).exists()
        )

    @override_settings(
        RUN_PRECHECK=True,
        RUN_OCR=True,
        RUN_FONT_REPAIR=False,
        RUN_FINALIZE_METADATA=False,
        RUN_LINK_TAG=False,
        RUN_ALT_TEXT=False,
        RUN_CONTENT_CHECK=False,
        RUN_POSTCHECK=True,
    )
    @patch("remediation.services.artifact_service.OpenDataLoaderAdapter", autospec=True)
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    def test_redelivered_task_resumes_without_rerunning_completed_steps(
        self, mock_vera_cls, mock_ocr_cls
    ) -> None:
        """ADR 0019 — the state a worker crash after OCR leaves behind: still `RUNNING`,
        precheck and OCR already recorded. Only postcheck should actually run.
        """
        remediation = RemediationFactory(
            with_stored_file=True, status=Remediation.JobStatus.RUNNING
        )
        RemediationArtifactFactory(
            remediation=remediation,
            step=RemediationArtifact.Step.PRECHECK,
            status=RemediationArtifact.StepStatus.COMPLETED,
            output_uri=remediation.source_pdf_uri,
        )
        VerificationResultFactory(
            remediation=remediation, step=RemediationArtifact.Step.PRECHECK, is_compliant=False
        )
        ocr_output_uri = f"remediations/{remediation.id}/ocr/test.pdf"
        write_fake_pdf(ocr_output_uri)
        RemediationArtifactFactory(
            remediation=remediation,
            step=RemediationArtifact.Step.OCR,
            status=RemediationArtifact.StepStatus.COMPLETED,
            output_uri=ocr_output_uri,
        )
        mock_vera_cls.return_value.validate.return_value = VerificationOutcome(
            is_compliant=True, failed_rules=[], verapdf_version="1.30.2"
        )

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, Remediation.JobStatus.COMPLIANT)
        self.assertEqual(remediation.final_output_uri, ocr_output_uri)
        mock_ocr_cls.return_value.extract.assert_not_called()
        mock_vera_cls.return_value.validate.assert_called_once()
        self.assertEqual(
            set(
                remediation.artifacts.filter(
                    status=RemediationArtifact.StepStatus.COMPLETED
                ).values_list("step", flat=True)
            ),
            {
                RemediationArtifact.Step.PRECHECK,
                RemediationArtifact.Step.OCR,
                RemediationArtifact.Step.POSTCHECK,
            },
        )

    @override_settings(
        RUN_PRECHECK=True,
        RUN_PAGE_ORIENTATION=False,
        RUN_OCR=False,
        RUN_FONT_REPAIR=False,
        RUN_FINALIZE_METADATA=False,
        RUN_LINK_TAG=False,
        RUN_ALT_TEXT=False,
        RUN_CONTENT_CHECK=True,
        RUN_POSTCHECK=True,
    )
    @patch("remediation.services.artifact_service.ContentCheckPikePdfAdapter", autospec=True)
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    def test_content_check_failure_does_not_block_postcheck(
        self, mock_vera_cls, mock_content_check_cls
    ) -> None:
        mock_vera_cls.return_value.validate.side_effect = [
            VerificationOutcome(is_compliant=False, failed_rules=[], verapdf_version="1.30.2"),
            VerificationOutcome(is_compliant=True, failed_rules=[], verapdf_version="1.30.2"),
        ]
        mock_content_check_cls.return_value.check.side_effect = AdapterError("boom")
        remediation = RemediationFactory(with_stored_file=True)

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, Remediation.JobStatus.COMPLIANT)
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.CONTENT_CHECK,
                status=RemediationArtifact.StepStatus.FAILED,
            ).exists()
        )
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.POSTCHECK,
                status=RemediationArtifact.StepStatus.COMPLETED,
            ).exists()
        )

    @override_settings(
        RUN_PRECHECK=True,
        RUN_OCR=True,
        RUN_FONT_REPAIR=False,
        RUN_FINALIZE_METADATA=False,
        RUN_LINK_TAG=False,
        RUN_ALT_TEXT=False,
        RUN_CONTENT_CHECK=False,
        RUN_POSTCHECK=True,
    )
    @patch("remediation.services.artifact_service.OpenDataLoaderAdapter", autospec=True)
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    def test_ocr_failure_does_not_abort_the_pipeline(self, mock_vera_cls, mock_ocr_cls) -> None:
        """ADR 0013 — unlike ContentCheckService (always non-blocking), OCRService used to abort
        the whole task on any AdapterError. This confirms it no longer does.
        """
        mock_vera_cls.return_value.validate.side_effect = [
            VerificationOutcome(is_compliant=False, failed_rules=[], verapdf_version="1.30.2"),
            VerificationOutcome(is_compliant=True, failed_rules=[], verapdf_version="1.30.2"),
        ]
        mock_ocr_cls.return_value.extract.side_effect = AdapterError("boom")
        remediation = RemediationFactory(with_stored_file=True)

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, Remediation.JobStatus.COMPLIANT)
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.OCR,
                status=RemediationArtifact.StepStatus.FAILED,
            ).exists()
        )
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.POSTCHECK,
                status=RemediationArtifact.StepStatus.COMPLETED,
            ).exists()
        )

    @override_settings(
        RUN_PRECHECK=True,
        RUN_PAGE_ORIENTATION=False,
        RUN_OCR=False,
        RUN_FONT_REPAIR=False,
        RUN_FINALIZE_METADATA=False,
        RUN_LINK_TAG=False,
        RUN_ALT_TEXT=False,
        RUN_CONTENT_CHECK=False,
        RUN_POSTCHECK=True,
    )
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    def test_precheck_adapter_crash_continues_to_postcheck(self, mock_adapter_cls) -> None:
        """precheck's own adapter crashing (not just a real non-compliant verdict) still
        doesn't stop the pipeline — ADR 0013's handle_verification_error default.
        """
        mock_adapter_cls.return_value.validate.side_effect = [
            AdapterError("verapdf crashed"),
            VerificationOutcome(is_compliant=True, failed_rules=[], verapdf_version="1.30.2"),
        ]
        remediation = RemediationFactory(with_stored_file=True)

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, Remediation.JobStatus.COMPLIANT)
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.PRECHECK,
                status=RemediationArtifact.StepStatus.FAILED,
                error="verapdf crashed",
            ).exists()
        )

    @override_settings(
        RUN_PRECHECK=True,
        RUN_PAGE_ORIENTATION=False,
        RUN_OCR=False,
        RUN_FONT_REPAIR=False,
        RUN_FINALIZE_METADATA=False,
        RUN_LINK_TAG=False,
        RUN_ALT_TEXT=False,
        RUN_CONTENT_CHECK=False,
        RUN_POSTCHECK=True,
    )
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    def test_postcheck_adapter_crash_fails_the_job_without_failing_the_task(
        self, mock_adapter_cls
    ) -> None:
        """postcheck's own adapter crashing still has to fail the job (there's no later
        check to fall back on, and it must never default to COMPLETE) — but per ADR 0013
        that's a PostCheckUnavailable, not a re-raised exception, so the task itself still succeeds.
        """
        mock_adapter_cls.return_value.validate.side_effect = [
            VerificationOutcome(is_compliant=False, failed_rules=[], verapdf_version="1.30.2"),
            AdapterError("verapdf crashed"),
        ]
        remediation = RemediationFactory(with_stored_file=True)

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, Remediation.JobStatus.ERROR)
        self.assertEqual(remediation.error, "postcheck: postcheck could not run: verapdf crashed")
        self.assertTrue(
            remediation.artifacts.filter(
                step=RemediationArtifact.Step.POSTCHECK,
                status=RemediationArtifact.StepStatus.FAILED,
                error="verapdf crashed",
            ).exists()
        )


@override_settings(
    TASKS={"default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}},
    MEDIA_ROOT=tempfile.mkdtemp(),
    RUN_PRECHECK=False,
    RUN_OCR=False,
    RUN_FONT_REPAIR=False,
    RUN_FINALIZE_METADATA=False,
    RUN_LINK_TAG=False,
    RUN_ALT_TEXT=False,
    RUN_CONTENT_CHECK=False,
    RUN_POSTCHECK=False,
)
class ProcessRemediationWebhookTests(TestCase):
    """ADR 0015 — `process_remediation`'s `finally` block enqueues `send_webhook_notification`
    for every `RemediationCallback` registered on the attempt, on every terminal path.
    """

    @patch("remediation.tasks.send_webhook_notification", autospec=True, spec_set=True)
    def test_enqueues_every_registered_callback_on_success(self, mock_send) -> None:
        remediation = RemediationFactory()
        callback_a = RemediationCallbackFactory(remediation=remediation)
        callback_b = RemediationCallbackFactory(remediation=remediation)

        process_remediation.enqueue(str(remediation.id))

        enqueued_ids = {call.args[0] for call in mock_send.enqueue.call_args_list}
        self.assertEqual(enqueued_ids, {str(callback_a.id), str(callback_b.id)})

    @parameterized.expand(
        [
            ("compliant", Remediation.JobStatus.COMPLIANT),
            ("noncompliant", Remediation.JobStatus.NONCOMPLIANT),
            ("error", Remediation.JobStatus.ERROR),
            ("skipped", Remediation.JobStatus.SKIPPED),
        ]
    )
    @patch("remediation.tasks.send_webhook_notification", autospec=True, spec_set=True)
    def test_redelivered_task_for_finished_remediation_is_a_noop(
        self, _name, status, mock_send
    ) -> None:
        """ADR 0019 — no steps re-run, timestamps untouched, no second round of webhooks."""
        remediation = RemediationFactory(status=status, completed_at=timezone.now())
        RemediationCallbackFactory(remediation=remediation)
        completed_at = remediation.completed_at

        result = process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(remediation.status, status)
        self.assertEqual(remediation.completed_at, completed_at)
        self.assertIsNone(remediation.started_at)
        self.assertFalse(remediation.artifacts.exists())
        mock_send.enqueue.assert_not_called()

    @patch("remediation.tasks.send_webhook_notification", autospec=True, spec_set=True)
    def test_does_not_enqueue_when_no_callbacks_registered(self, mock_send) -> None:
        remediation = RemediationFactory()

        process_remediation.enqueue(str(remediation.id))

        mock_send.enqueue.assert_not_called()

    @override_settings(RUN_PRECHECK=True, RUN_POSTCHECK=True)
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    @patch("remediation.tasks.send_webhook_notification", autospec=True, spec_set=True)
    def test_enqueues_callback_when_already_compliant(self, mock_send, mock_adapter_cls) -> None:
        mock_adapter_cls.return_value.validate.return_value = VerificationOutcome(
            is_compliant=True, failed_rules=[], verapdf_version="1.30.2"
        )
        remediation = RemediationFactory(with_stored_file=True)
        callback = RemediationCallbackFactory(remediation=remediation)

        process_remediation.enqueue(str(remediation.id))

        mock_send.enqueue.assert_called_once_with(str(callback.id))

    @override_settings(RUN_PRECHECK=True, RUN_POSTCHECK=True)
    @patch("remediation.services.verification_service.VeraPDFAdapter", autospec=True)
    @patch("remediation.tasks.send_webhook_notification", autospec=True, spec_set=True)
    def test_enqueues_callback_when_not_compliant(self, mock_send, mock_adapter_cls) -> None:
        mock_adapter_cls.return_value.validate.side_effect = [
            VerificationOutcome(is_compliant=False, failed_rules=[], verapdf_version="1.30.2"),
            VerificationOutcome(is_compliant=False, failed_rules=[], verapdf_version="1.30.2"),
        ]
        remediation = RemediationFactory(with_stored_file=True)
        callback = RemediationCallbackFactory(remediation=remediation)

        process_remediation.enqueue(str(remediation.id))

        mock_send.enqueue.assert_called_once_with(str(callback.id))

    @override_settings(RUN_PRECHECK=True)
    @patch("remediation.tasks.PrecheckService.run", side_effect=RuntimeError("db exploded"))
    @patch("remediation.tasks.send_webhook_notification", autospec=True, spec_set=True)
    def test_enqueues_callback_even_when_the_task_itself_fails(self, mock_send, mock_run) -> None:
        """The generic `except Exception` branch re-raises after `mark_error` — `finally`
        still has to fire and enqueue every registered callback before that re-raise
        propagates out of the task.
        """
        remediation = RemediationFactory()
        callback = RemediationCallbackFactory(remediation=remediation)

        result = process_remediation.enqueue(str(remediation.id))

        self.assertEqual(result.status, TaskResultStatus.FAILED)
        mock_send.enqueue.assert_called_once_with(str(callback.id))


@override_settings(
    TASKS={"default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}},
    MEDIA_ROOT=tempfile.mkdtemp(),
)
class SendWebhookNotificationTaskTests(TestCase):
    @patch("remediation.tasks.WebhookClient", autospec=True)
    def test_builds_payload_with_download_url_when_final_output_uri_set(
        self, mock_client_cls
    ) -> None:
        remediation = RemediationFactory(
            status=Remediation.JobStatus.COMPLIANT, final_output_uri="remediations/final.pdf"
        )
        callback = RemediationCallbackFactory(remediation=remediation)

        send_webhook_notification.enqueue(str(callback.id))

        mock_client_cls.return_value.notify.assert_called_once()
        call = mock_client_cls.return_value.notify.call_args
        self.assertEqual(call.args[0], callback.callback_url)
        self.assertEqual(call.kwargs["secret"], remediation.service_account.webhook_secret)
        payload = call.kwargs["payload"]
        self.assertEqual(payload["remediation_id"], str(remediation.id))
        self.assertEqual(payload["document_id"], remediation.content_hash)
        self.assertEqual(payload["status"], Remediation.JobStatus.COMPLIANT)
        self.assertIn("download_url", payload)
        self.assertNotIn("error", payload)

    @patch("remediation.tasks.WebhookClient", autospec=True)
    def test_payload_includes_pipeline_version_and_verification_results(
        self, mock_client_cls
    ) -> None:
        remediation = RemediationFactory(
            status=Remediation.JobStatus.NONCOMPLIANT, pipeline_version="3.2.0"
        )
        failed_rule = FailedRuleFactory(clause="7.1", severity=Severity.CRITICAL.value)
        VerificationResultFactory(
            remediation=remediation,
            step=RemediationArtifact.Step.POSTCHECK,
            is_compliant=False,
            failed_rules=[failed_rule],
        )
        callback = RemediationCallbackFactory(remediation=remediation)

        send_webhook_notification.enqueue(str(callback.id))

        payload = mock_client_cls.return_value.notify.call_args.kwargs["payload"]
        self.assertEqual(payload["pipeline_version"], "3.2.0")
        self.assertEqual(
            payload["verification_results"],
            [
                {
                    "step": RemediationArtifact.Step.POSTCHECK.value,
                    "is_compliant": False,
                    "verapdf_version": "1.30.2",
                    "failed_rules": [failed_rule],
                }
            ],
        )
        # Same values and shape as the API, so a webhook and a status poll agree.
        api_data = RemediationSerializer(remediation).data
        self.assertEqual(payload["pipeline_version"], api_data["pipeline_version"])
        self.assertEqual(payload["verification_results"], api_data["verification_results"])
        # WebhookClient sends the payload as JSON.
        json.dumps(payload)

    @patch("remediation.tasks.WebhookClient", autospec=True)
    def test_payload_verification_results_empty_when_none_recorded(self, mock_client_cls) -> None:
        remediation = RemediationFactory(status=Remediation.JobStatus.COMPLIANT)
        callback = RemediationCallbackFactory(remediation=remediation)

        send_webhook_notification.enqueue(str(callback.id))

        payload = mock_client_cls.return_value.notify.call_args.kwargs["payload"]
        self.assertEqual(payload["verification_results"], [])

    @parameterized.expand(
        [
            ("noncompliant", Remediation.JobStatus.NONCOMPLIANT),
            ("error", Remediation.JobStatus.ERROR),
        ]
    )
    @patch("remediation.tasks.WebhookClient", autospec=True)
    def test_builds_payload_with_error_when_noncompliant_or_error(
        self, _name, status, mock_client_cls
    ) -> None:
        remediation = RemediationFactory(status=status, error="postcheck: not compliant")
        callback = RemediationCallbackFactory(remediation=remediation)

        send_webhook_notification.enqueue(str(callback.id))

        payload = mock_client_cls.return_value.notify.call_args.kwargs["payload"]
        self.assertEqual(payload["error"], "postcheck: not compliant")
        self.assertNotIn("download_url", payload)

    @patch("remediation.tasks.WebhookClient", autospec=True)
    def test_no_download_url_when_final_output_uri_blank(self, mock_client_cls) -> None:
        remediation = RemediationFactory(status=Remediation.JobStatus.QUEUED)
        callback = RemediationCallbackFactory(remediation=remediation)

        send_webhook_notification.enqueue(str(callback.id))

        payload = mock_client_cls.return_value.notify.call_args.kwargs["payload"]
        self.assertNotIn("download_url", payload)

    @patch("remediation.tasks.WebhookClient", autospec=True)
    def test_delivery_failure_retries_until_max_attempts_then_gives_up(
        self, mock_client_cls
    ) -> None:
        """ImmediateBackend ignores `run_after` and executes a re-enqueued attempt
        synchronously right here (see the caveat in `send_webhook_notification`'s
        docstring), so one top-level call exhausts every attempt before returning —
        `WebhookClient.notify` ends up called once per attempt, `MAX_WEBHOOK_ATTEMPTS`
        times in total.
        """
        mock_client_cls.return_value.notify.side_effect = WebhookDeliveryError("boom")
        remediation = RemediationFactory(status=Remediation.JobStatus.COMPLIANT)
        callback = RemediationCallbackFactory(remediation=remediation)

        send_webhook_notification.enqueue(str(callback.id))

        self.assertEqual(
            mock_client_cls.return_value.notify.call_count, settings.MAX_WEBHOOK_ATTEMPTS
        )

    @patch("remediation.tasks.WebhookClient", autospec=True)
    def test_raises_once_max_attempts_reached_instead_of_reenqueueing(
        self, mock_client_cls
    ) -> None:
        mock_client_cls.return_value.notify.side_effect = WebhookDeliveryError("boom")
        remediation = RemediationFactory(status=Remediation.JobStatus.COMPLIANT)
        callback = RemediationCallbackFactory(remediation=remediation)

        result = send_webhook_notification.enqueue(
            str(callback.id), attempt=settings.MAX_WEBHOOK_ATTEMPTS
        )

        self.assertEqual(result.status, TaskResultStatus.FAILED)


@override_settings(
    TASKS={"default": {"BACKEND": "django_tasks_db.DatabaseBackend"}},
    MEDIA_ROOT=tempfile.mkdtemp(),
    RUN_PRECHECK=False,
    RUN_OCR=False,
    RUN_FONT_REPAIR=False,
    RUN_FINALIZE_METADATA=False,
    RUN_LINK_TAG=False,
    RUN_ALT_TEXT=False,
    RUN_CONTENT_CHECK=False,
    RUN_POSTCHECK=False,
)
class DatabaseBackendWorkerTests(TransactionTestCase):
    """ADR 0020 — tasks are queued in Postgres and only run when `db_worker` picks them up.
    `--batch` makes the worker run everything that's due, then exit, so tests can drive it.

    `TransactionTestCase`, not `TestCase`: the worker calls `close_old_connections()` on
    every loop, which on Postgres closes the connection mid-way through `TestCase`'s
    wrapping transaction and breaks every query after it. SQLite's in-memory database never
    closes its connection, so this only shows up on Postgres.
    """

    def run_worker(self) -> None:
        call_command("db_worker", batch=True, startup_delay=False, reload=False, verbosity=0)

    def test_enqueue_queues_pipeline_for_worker_instead_of_running_inline(self) -> None:
        remediation = RemediationFactory()

        process_remediation.enqueue(str(remediation.id))

        remediation.refresh_from_db()
        self.assertEqual(remediation.status, Remediation.JobStatus.QUEUED)

        self.run_worker()

        remediation.refresh_from_db()
        self.assertEqual(remediation.status, Remediation.JobStatus.SKIPPED)

    @patch("remediation.tasks.WebhookClient", autospec=True)
    def test_webhook_retry_waits_for_its_backoff_before_running(self, mock_client_cls) -> None:
        """The whole point of this backend for ADR 0015's webhooks: a failed delivery's
        retry is held back until `run_after`, not fired straight away like under
        `ImmediateBackend`.
        """
        mock_client_cls.return_value.notify.side_effect = WebhookDeliveryError("boom")
        callback = RemediationCallbackFactory(
            remediation=RemediationFactory(status=Remediation.JobStatus.COMPLIANT)
        )
        send_webhook_notification.enqueue(str(callback.id))

        self.run_worker()

        retry = DBTaskResult.objects.get(status=TaskResultStatus.READY)
        self.assertEqual(retry.task_result.kwargs, {"attempt": 2})
        self.assertAlmostEqual(
            (retry.run_after - timezone.now()).total_seconds(),
            settings.WEBHOOK_BACKOFF_BASE_SECONDS,
            delta=5,
        )

        self.run_worker()

        self.assertEqual(mock_client_cls.return_value.notify.call_count, 1)

        DBTaskResult.objects.filter(pk=retry.pk).update(run_after=timezone.now())
        self.run_worker()

        self.assertEqual(mock_client_cls.return_value.notify.call_count, 2)

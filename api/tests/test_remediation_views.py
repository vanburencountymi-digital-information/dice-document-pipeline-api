from __future__ import annotations

import json
import tempfile
from unittest.mock import PropertyMock, patch

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from django.urls import reverse
from parameterized import parameterized
from rest_framework.test import APIRequestFactory

from accounts.models import IncompleteLimitsError, ServiceAccount
from accounts.tests.factories import ServiceAccountFactory
from api.serializers import NO_FINISHED_RESULT_CODE, NoFinishedResultSerializer
from api.views import CreateRemediationView, DocumentDownloadView, DocumentStatusView
from remediation.models import Remediation
from remediation.tests.factories import (
    PdfUploadFactory,
    RemediationCallbackFactory,
    RemediationFactory,
)


class CreateRemediationViewTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.url = reverse("submit-document")
        cls.service_account = ServiceAccountFactory()

    def setUp(self) -> None:
        self.factory = APIRequestFactory()
        self.view = CreateRemediationView.as_view()

    def _post(self, data):
        request = self.factory.post(
            self.url,
            data,
            format="multipart",
            HTTP_AUTHORIZATION=f"Token {self.service_account.token}",
        )
        return self.view(request)

    def _post_as(self, service_account, data):
        request = self.factory.post(
            self.url,
            data,
            format="multipart",
            HTTP_AUTHORIZATION=f"Token {service_account.token}",
        )
        return self.view(request)

    @staticmethod
    def _makes_a_job_for_the_caller(service_account, _file, force=False, before_create=None):
        """Stands in for `get_or_create_from_upload` making a real job for the caller (after
        running the limit check the view hands it, as the real one does)."""
        if before_create is not None:
            before_create()
        return RemediationFactory(service_account=service_account), True

    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_over_the_rate_limit_returns_429_and_creates_nothing(
        self, mock_service_cls, mock_process_remediation
    ) -> None:
        account = ServiceAccountFactory(rate_limit_count=1, rate_limit_period="day")
        service = mock_service_cls.return_value
        service.get_or_create_from_upload.side_effect = self._makes_a_job_for_the_caller
        first = self._post_as(account, {"file": PdfUploadFactory()})

        second = self._post_as(account, {"file": PdfUploadFactory()})

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 429)
        self.assertEqual(Remediation.objects.filter(service_account=account).count(), 1)
        self.assertEqual(mock_process_remediation.enqueue.call_count, 1)
        self.assertGreater(int(second["Retry-After"]), 0)
        self.assertEqual(second.data["limit"], "rate")
        self.assertEqual(second.data["remaining"], 0)
        self.assertEqual(second["X-RateLimit-Remaining"], "0")
        self.assertIn("resets_at", second.data)

    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_a_limit_of_zero_rejects_every_submission(
        self, mock_service_cls, mock_process_remediation
    ) -> None:
        account = ServiceAccountFactory(rate_limit_count=0, rate_limit_period="day")
        service = mock_service_cls.return_value
        service.get_or_create_from_upload.side_effect = self._makes_a_job_for_the_caller

        response = self._post_as(account, {"file": PdfUploadFactory()})

        self.assertEqual(response.status_code, 429)
        self.assertFalse(Remediation.objects.filter(service_account=account).exists())
        mock_process_remediation.enqueue.assert_not_called()

    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_a_resubmit_of_an_accepted_file_is_not_turned_away_at_the_limit(
        self, mock_service_cls, mock_process_remediation
    ) -> None:
        account = ServiceAccountFactory(rate_limit_count=1, rate_limit_period="day")
        existing = RemediationFactory(service_account=account)  # the limit is now used up
        service = mock_service_cls.return_value
        service.get_or_create_from_upload.return_value = (existing, False)
        service.claim_enqueue.return_value = False

        responses = [self._post_as(account, {"file": PdfUploadFactory()}) for _ in range(3)]

        self.assertEqual([r.status_code for r in responses], [200, 200, 200])
        mock_process_remediation.enqueue.assert_not_called()

    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_a_stuck_existing_job_is_queued_again(
        self, mock_service_cls, mock_process_remediation
    ) -> None:
        remediation = RemediationFactory()
        service = mock_service_cls.return_value
        service.get_or_create_from_upload.return_value = (remediation, False)
        service.claim_enqueue.return_value = True

        response = self._post({"file": PdfUploadFactory()})

        self.assertEqual(response.status_code, 200)
        mock_process_remediation.enqueue.assert_called_once_with(str(remediation.id))

    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_unlimited_account_is_not_throttled(
        self, mock_service_cls, mock_process_remediation
    ) -> None:
        account = ServiceAccountFactory(unlimited=True)
        mock_service_cls.return_value.get_or_create_from_upload.side_effect = (
            self._makes_a_job_for_the_caller
        )

        responses = [self._post_as(account, {"file": PdfUploadFactory()}) for _ in range(3)]

        self.assertEqual([r.status_code for r in responses], [201, 201, 201])
        self.assertNotIn("X-RateLimit-Limit", responses[-1])

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_incomplete_limits_are_denied(self, mock_service_cls) -> None:
        account = ServiceAccountFactory()

        with patch.object(
            ServiceAccount,
            "rate_limit",
            new_callable=PropertyMock,
            side_effect=IncompleteLimitsError(account.pk),
        ):
            response = self._post_as(account, {"file": PdfUploadFactory()})

        self.assertEqual(response.status_code, 403)
        mock_service_cls.return_value.get_or_create_from_upload.assert_not_called()

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_create_remediation_without_file_returns_400(self, mock_service_cls) -> None:
        response = self._post({})

        self.assertEqual(response.status_code, 400)
        mock_service_cls.assert_not_called()

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_create_remediation_rejects_non_pdf_returns_400(self, mock_service_cls) -> None:
        uploaded_file = PdfUploadFactory(
            name="test.txt", content=b"not a pdf", content_type="text/plain"
        )

        response = self._post({"file": uploaded_file})

        self.assertEqual(response.status_code, 400)
        mock_service_cls.assert_not_called()

    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_new_upload_calls_service_enqueues_task_and_returns_201(
        self, mock_service_cls, mock_process_remediation
    ) -> None:

        remediation = RemediationFactory()
        mock_service_cls.return_value.get_or_create_from_upload.return_value = (
            remediation,
            True,
        )

        response = self._post({"file": PdfUploadFactory()})

        service_account, uploaded_file = (
            mock_service_cls.return_value.get_or_create_from_upload.call_args.args
        )
        self.assertEqual(service_account, self.service_account)
        self.assertEqual(uploaded_file.name, "test.pdf")
        mock_process_remediation.enqueue.assert_called_once_with(str(remediation.id))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["id"], str(remediation.id))

    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_force_flag_is_passed_through_to_the_service(
        self, mock_service_cls, mock_process_remediation
    ) -> None:
        remediation = RemediationFactory()
        mock_service_cls.return_value.get_or_create_from_upload.return_value = (
            remediation,
            True,
        )

        self._post({"file": PdfUploadFactory(), "force": "true"})

        self.assertTrue(
            mock_service_cls.return_value.get_or_create_from_upload.call_args.kwargs["force"]
        )

    @patch("api.views.send_webhook_notification", autospec=True, spec_set=True)
    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_omitting_callback_url_does_not_register_one(
        self, mock_service_cls, mock_process_remediation, mock_send_webhook
    ) -> None:
        remediation = RemediationFactory()
        mock_service_cls.return_value.get_or_create_from_upload.return_value = (remediation, True)

        self._post({"file": PdfUploadFactory()})

        mock_service_cls.return_value.register_callback.assert_not_called()
        mock_send_webhook.enqueue.assert_not_called()

    @patch("api.views.send_webhook_notification", autospec=True, spec_set=True)
    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_callback_url_registers_a_callback_on_the_resolved_remediation(
        self, mock_service_cls, mock_process_remediation, mock_send_webhook
    ) -> None:
        remediation = RemediationFactory(status=Remediation.JobStatus.QUEUED)
        mock_service_cls.return_value.get_or_create_from_upload.return_value = (remediation, True)
        callback = RemediationCallbackFactory.build(remediation=remediation)
        mock_service_cls.return_value.register_callback.return_value = (callback, True)

        self._post({"file": PdfUploadFactory(), "callback_url": "https://example.com/webhook"})

        mock_service_cls.return_value.register_callback.assert_called_once_with(
            remediation, "https://example.com/webhook"
        )
        # Not yet terminal — no reason to fire immediately; process_remediation will run it.
        mock_send_webhook.enqueue.assert_not_called()

    @patch("api.views.send_webhook_notification", autospec=True, spec_set=True)
    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_callback_url_on_an_already_terminal_attempt_fires_immediately(
        self, mock_service_cls, mock_process_remediation, mock_send_webhook
    ) -> None:
        remediation = RemediationFactory(status=Remediation.JobStatus.COMPLIANT)
        mock_service_cls.return_value.get_or_create_from_upload.return_value = (remediation, False)
        mock_service_cls.return_value.claim_enqueue.return_value = False
        callback = RemediationCallbackFactory.build(remediation=remediation)
        mock_service_cls.return_value.register_callback.return_value = (callback, True)

        self._post({"file": PdfUploadFactory(), "callback_url": "https://example.com/webhook"})

        mock_send_webhook.enqueue.assert_called_once_with(str(callback.id))

    @patch("api.views.send_webhook_notification", autospec=True, spec_set=True)
    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_reregistering_an_existing_callback_on_a_terminal_attempt_does_not_refire(
        self, mock_service_cls, mock_process_remediation, mock_send_webhook
    ) -> None:
        remediation = RemediationFactory(status=Remediation.JobStatus.COMPLIANT)
        mock_service_cls.return_value.get_or_create_from_upload.return_value = (remediation, False)
        mock_service_cls.return_value.claim_enqueue.return_value = False
        callback = RemediationCallbackFactory.build(remediation=remediation)
        mock_service_cls.return_value.register_callback.return_value = (callback, False)

        self._post({"file": PdfUploadFactory(), "callback_url": "https://example.com/webhook"})

        mock_send_webhook.enqueue.assert_not_called()

    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_existing_upload_skips_enqueue_and_returns_200(
        self, mock_service_cls, mock_process_remediation
    ) -> None:
        remediation = RemediationFactory.build()
        mock_service_cls.return_value.get_or_create_from_upload.return_value = (
            remediation,
            False,
        )
        mock_service_cls.return_value.claim_enqueue.return_value = False

        response = self._post({"file": PdfUploadFactory()})

        mock_process_remediation.enqueue.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], str(remediation.id))

    @patch(
        "remediation.serializers.remediation_serializers.check_webhook_url",
        autospec=True,
        spec_set=True,
    )
    @patch("api.views.send_webhook_notification", autospec=True, spec_set=True)
    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_dedupe_only_hit_returns_200_and_sends_the_callback(
        self, mock_service_cls, mock_process, mock_webhook, _mock_check_url
    ) -> None:
        remediation = RemediationFactory(
            service_account=self.service_account, status=Remediation.JobStatus.COMPLIANT
        )
        callback = RemediationCallbackFactory(remediation=remediation)
        service = mock_service_cls.return_value
        service.find_finished_attempt.return_value = remediation
        service.register_callback.return_value = (callback, True)
        service.claim_enqueue.return_value = False

        response = self._post(
            {
                "file": PdfUploadFactory(),
                "dedupe_only": "true",
                "callback_url": "https://example.com/hook",
            }
        )

        self.assertEqual(response.status_code, 200)
        mock_webhook.enqueue.assert_called_once_with(str(callback.id))
        mock_process.enqueue.assert_not_called()
        service.get_or_create_from_upload.assert_not_called()

    @patch("api.views.process_remediation", autospec=True, spec_set=True)
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_dedupe_only_miss_returns_404_and_makes_nothing(
        self, mock_service_cls, mock_process
    ) -> None:
        service = mock_service_cls.return_value
        service.find_finished_attempt.return_value = None

        response = self._post({"file": PdfUploadFactory(), "dedupe_only": "true"})

        self.assertEqual(response.status_code, 404)
        service.get_or_create_from_upload.assert_not_called()
        mock_process.enqueue.assert_not_called()

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_dedupe_only_miss_carries_a_code_a_client_can_match_on(self, mock_service_cls) -> None:
        mock_service_cls.return_value.find_finished_attempt.return_value = None

        response = self._post({"file": PdfUploadFactory(), "dedupe_only": "true"})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["code"], NO_FINISHED_RESULT_CODE)
        # The value itself is a contract with the WordPress plugin: do not change it casually.
        self.assertEqual(response.data["code"], "no_finished_result")
        self.assertTrue(response.data["detail"])
        # The body is exactly what the schema documents, no more and no less.
        self.assertEqual(set(response.data), set(NoFinishedResultSerializer().fields))

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_dedupe_only_with_force_returns_400(self, mock_service_cls) -> None:
        response = self._post({"file": PdfUploadFactory(), "dedupe_only": "true", "force": "true"})

        self.assertEqual(response.status_code, 400)
        mock_service_cls.assert_not_called()


class DocumentStatusViewTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.service_account = ServiceAccountFactory()

    def setUp(self) -> None:
        self.factory = APIRequestFactory()
        self.view = DocumentStatusView.as_view()

    def _get(self, content_hash):
        url = reverse("document-status", kwargs={"content_hash": content_hash})
        request = self.factory.get(url, HTTP_AUTHORIZATION=f"Token {self.service_account.token}")
        return self.view(request, content_hash=content_hash)

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_returns_serialized_remediation_when_service_finds_one(self, mock_service_cls) -> None:
        remediation = RemediationFactory.build(content_hash="abc123")
        mock_service_cls.return_value.latest_for_document.return_value = remediation

        response = self._get("abc123")

        mock_service_cls.return_value.latest_for_document.assert_called_once_with(
            self.service_account, "abc123"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], str(remediation.id))

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_returns_404_when_service_finds_nothing(self, mock_service_cls) -> None:
        mock_service_cls.return_value.latest_for_document.return_value = None

        response = self._get("abc123")

        self.assertEqual(response.status_code, 404)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class DocumentDownloadViewTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.service_account = ServiceAccountFactory()

    def setUp(self) -> None:
        self.factory = APIRequestFactory()
        self.view = DocumentDownloadView.as_view()

    def _get(self, content_hash, accept="*/*"):
        url = reverse("document-download", kwargs={"content_hash": content_hash})
        request = self.factory.get(
            url,
            HTTP_AUTHORIZATION=f"Token {self.service_account.token}",
            HTTP_ACCEPT=accept,
        )
        return self.view(request, content_hash=content_hash)

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_returns_the_file_for_a_complete_remediation(self, mock_service_cls) -> None:
        output_path = default_storage.save("remediations/output.pdf", ContentFile(b"%PDF-1.4 done"))
        remediation = RemediationFactory.build(
            content_hash="abc123",
            status=Remediation.JobStatus.COMPLIANT,
            final_output_uri=output_path,
            original_filename="document.pdf",
        )
        mock_service_cls.return_value.latest_for_document.return_value = remediation

        response = self._get("abc123")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.4 done")
        self.assertEqual(response["Content-Type"], "application/pdf")

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_returns_the_file_for_a_failed_but_partially_remediated_attempt(
        self, mock_service_cls
    ) -> None:
        """ADR 0013/0015 — a NONCOMPLIANT attempt still has something downloadable."""
        output_path = default_storage.save("remediations/partial.pdf", ContentFile(b"partial"))
        remediation = RemediationFactory.build(
            content_hash="abc123",
            status=Remediation.JobStatus.NONCOMPLIANT,
            final_output_uri=output_path,
        )
        mock_service_cls.return_value.latest_for_document.return_value = remediation

        response = self._get("abc123")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"partial")

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_returns_404_when_nothing_produced_yet(self, mock_service_cls) -> None:
        remediation = RemediationFactory.build(
            content_hash="abc123", status=Remediation.JobStatus.QUEUED
        )
        mock_service_cls.return_value.latest_for_document.return_value = remediation

        response = self._get("abc123")

        self.assertEqual(response.status_code, 404)

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_returns_404_when_no_remediation_found(self, mock_service_cls) -> None:
        mock_service_cls.return_value.latest_for_document.return_value = None

        response = self._get("abc123")

        self.assertEqual(response.status_code, 404)

    @parameterized.expand(
        [("pdf", "application/pdf"), ("json", "application/json"), ("any", "*/*")]
    )
    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_serves_the_file_whatever_the_accept_header(
        self, _name, accept, mock_service_cls
    ) -> None:
        output_path = default_storage.save("remediations/accept.pdf", ContentFile(b"%PDF-1.4"))
        remediation = RemediationFactory.build(
            content_hash="abc123",
            status=Remediation.JobStatus.COMPLIANT,
            final_output_uri=output_path,
        )
        mock_service_cls.return_value.latest_for_document.return_value = remediation

        response = self._get("abc123", accept=accept)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("attachment", response["Content-Disposition"])

    @patch("api.views.RemediationService", autospec=True, spec_set=True)
    def test_404_is_json_even_when_pdf_was_requested(self, mock_service_cls) -> None:
        mock_service_cls.return_value.latest_for_document.return_value = None

        response = self._get("abc123", accept="application/pdf")
        response.render()

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertIn("detail", json.loads(response.content))

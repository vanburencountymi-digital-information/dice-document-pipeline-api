from __future__ import annotations

import os
import tempfile
from unittest.mock import call, create_autospec, patch

import boto3
from django.core.files.storage import default_storage
from django.db import OperationalError
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from moto import mock_aws
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from common.error_logging.client import ErrorLoggingClient
from remediation.adapters.alt_text.claude_vision import ClaudeVisionClient
from remediation.adapters.alt_text.pike_pdf import (
    PikePdfAdapter as AltTextPikePdfAdapter,
)
from remediation.adapters.base import (
    AdapterError,
    AltText,
    FigureCandidate,
    NoDescriptionError,
    TurnResult,
    VerificationOutcome,
)
from remediation.adapters.content_check.pike_pdf import (
    PikePdfAdapter as ContentCheckPikePdfAdapter,
)
from remediation.adapters.font_repair.pike_pdf import (
    PikePdfAdapter as FontRepairPikePdfAdapter,
)
from remediation.adapters.link.pike_pdf import PikePdfAdapter as LinkPikePdfAdapter
from remediation.adapters.metadata.pike_pdf import PikePdfAdapter
from remediation.adapters.ocr.open_data_loader import OpenDataLoaderAdapter
from remediation.adapters.page_orientation.tesseract import TesseractAdapter
from remediation.adapters.verification.vera_pdf import VeraPDFAdapter
from remediation.models import (
    Remediation,
    RemediationArtifact,
    RemediationContentCheck,
)
from remediation.services.artifact_service import (
    DEFAULT_TITLE,
    AltTextService,
    ArtifactService,
    ContentCheckService,
    FontRepairService,
    LinkService,
    MetadataService,
    OCRService,
    PageOrientationService,
    TransformService,
)
from remediation.services.cached_alt_text_service import CachedAltTextService
from remediation.services.remediation_service import RemediationService
from remediation.services.verification_service import PrecheckService
from remediation.tests.factories import (
    RemediationArtifactFactory,
    RemediationContentCheckFactory,
    RemediationFactory,
)
from remediation.tests.helpers import (
    assert_step_continues_on_adapter_error,
    fake_adapter_output,
)


class ArtifactServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.remediation = RemediationFactory()
        cls.service = ArtifactService()
        cls.service.step = RemediationArtifact.Step.OCR

    def test_construct_output_dir_keys_path_by_document_and_step(self) -> None:
        remediation = RemediationFactory(content_hash="abc123")

        output_dir = self.service.construct_output_dir(remediation)

        expected = f"remediations/{remediation.service_account_id}/abc123/{remediation.id}/ocr/"
        self.assertEqual(output_dir, expected)

    def test_mark_completed_records_completed_status_and_output_uri(self) -> None:
        artifact = self.service.mark_completed(self.remediation, "local:///tmp/output.pdf")

        self.assertEqual(artifact.remediation, self.remediation)
        self.assertEqual(artifact.step, RemediationArtifact.Step.OCR)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, "local:///tmp/output.pdf")
        self.assertEqual(artifact.error, "")

    def test_mark_skipped_records_skipped_status_and_reason(self) -> None:
        artifact = self.service.mark_skipped(self.remediation, "no untagged figures")

        self.assertEqual(artifact.remediation, self.remediation)
        self.assertEqual(artifact.step, RemediationArtifact.Step.OCR)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.SKIPPED)
        self.assertEqual(artifact.error, "no untagged figures")
        self.assertEqual(artifact.output_uri, "")

    def test_mark_failed_records_failed_status_and_error(self) -> None:
        artifact = self.service.mark_failed(self.remediation, "Timeout error during OCR")

        self.assertEqual(artifact.remediation, self.remediation)
        self.assertEqual(artifact.step, RemediationArtifact.Step.OCR)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.FAILED)
        self.assertEqual(artifact.error, "Timeout error during OCR")
        self.assertEqual(artifact.output_uri, "")

    def test_mark_completed_for_step_already_recorded_updates_existing_row(self) -> None:
        RemediationArtifactFactory(
            remediation=self.remediation,
            step=RemediationArtifact.Step.OCR,
            status=RemediationArtifact.StepStatus.FAILED,
            error="Timeout error during OCR",
        )

        artifact = self.service.mark_completed(self.remediation, "local:///tmp/output-2.pdf")

        self.assertEqual(
            self.remediation.artifacts.filter(step=RemediationArtifact.Step.OCR).count(), 1
        )
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, "local:///tmp/output-2.pdf")
        self.assertEqual(artifact.error, "")

    @parameterized.expand(
        [
            ("completed", RemediationArtifact.StepStatus.COMPLETED, "remediations/prior.pdf"),
            ("failed", RemediationArtifact.StepStatus.FAILED, None),
            ("skipped", RemediationArtifact.StepStatus.SKIPPED, None),
        ]
    )
    def test_completed_output_uri_only_counts_completed_steps(
        self, _name, status, expected
    ) -> None:
        remediation = RemediationFactory()
        RemediationArtifactFactory(
            remediation=remediation,
            step=RemediationArtifact.Step.OCR,
            status=status,
            output_uri="remediations/prior.pdf",
        )

        self.assertEqual(self.service.completed_output_uri(remediation), expected)

    @parameterized.expand(
        [
            ("enabled", True, False),
            ("disabled", False, True),
        ]
    )
    def test_is_disabled_reflects_setting(self, _name, setting_value, expected) -> None:
        with override_settings(RUN_OCR=setting_value):
            self.assertEqual(self.service.is_disabled(), expected)

    def test_record_skip_records_skipped_status_with_setting_name_reason(self) -> None:
        artifact = self.service.record_skip(self.remediation)

        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.SKIPPED)
        self.assertEqual(artifact.error, "RUN_OCR is disabled")


class _UnchangedService(TransformService):
    """A `TransformService` whose tool finds nothing to change."""

    step = RemediationArtifact.Step.LINK_TAG

    def transform(self, remediation: Remediation, pdf_path: str, *, output_dir: str) -> None:
        return None


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class TransformServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.remediation = RemediationFactory(with_stored_file=True)

    @patch.object(_UnchangedService, "persist_output", autospec=True, spec_set=True)
    def test_unchanged_file_completes_the_step_without_an_upload(self, persist_output) -> None:
        source = self.remediation.source_pdf_uri

        result = _UnchangedService().run(self.remediation, pdf_uri=source)

        self.assertEqual(result, source)
        persist_output.assert_not_called()
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.LINK_TAG)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, source)

    def test_a_step_without_transform_cannot_be_made(self) -> None:
        class Forgetful(TransformService):
            step = RemediationArtifact.Step.LINK_TAG

        with self.assertRaises(TypeError):
            Forgetful()  # type: ignore[abstract]


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class PageOrientationServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.remediation = RemediationFactory(with_stored_file=True)

    def setUp(self) -> None:
        self.adapter = create_autospec(TesseractAdapter, spec_set=True)

    def _run(self) -> str:
        return PageOrientationService(adapter=self.adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

    def _artifact(self) -> RemediationArtifact:
        return self.remediation.artifacts.get(step=RemediationArtifact.Step.PAGE_ORIENTATION)

    def test_turned_pages_are_saved_and_named_in_the_log(self) -> None:
        write = fake_adapter_output(filename="test.pdf")
        self.adapter.turn_upright.side_effect = lambda path, *, output_dir: TurnResult(
            write(output_dir=output_dir), [2, 5]
        )

        with self.assertLogs("remediation.services.artifact_service", level="INFO") as logs:
            result = self._run()

        self.assertIn(f"/{self.remediation.id}/page_orientation/", result)
        self.assertEqual(self._artifact().output_uri, result)
        self.assertIn("turned pages [2, 5] upright", logs.output[0])

    def test_nothing_to_turn_hands_the_input_on(self) -> None:
        self.adapter.turn_upright.return_value = None

        result = self._run()

        self.assertEqual(result, self.remediation.source_pdf_uri)
        self.assertEqual(self._artifact().status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(self._artifact().output_uri, self.remediation.source_pdf_uri)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class OCRServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.service_account = ServiceAccountFactory()
        cls.remediation = RemediationFactory(
            service_account=cls.service_account,
            content_hash="abc123",
            source_pdf_uri=f"remediations/{cls.service_account.id}/abc123/test.pdf",
            with_stored_file=True,
        )

    def setUp(self) -> None:
        self.adapter = create_autospec(OpenDataLoaderAdapter, spec_set=True)

    def test_run_returns_output_uri_and_records_completed_artifact(self) -> None:
        self.adapter.extract.side_effect = fake_adapter_output(filename="test.pdf")

        result = OCRService(adapter=self.adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        expected_uri = (
            f"remediations/{self.service_account.id}/abc123/{self.remediation.id}/ocr/test.pdf"
        )
        self.assertEqual(result, expected_uri)
        self.adapter.extract.assert_called_once()
        called_pdf_path = self.adapter.extract.call_args.args[0]
        self.assertEqual(os.path.basename(called_pdf_path), "test.pdf")
        with default_storage.open(expected_uri) as f:
            self.assertEqual(f.read(), b"%PDF-1.4 repaired")
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.OCR)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, expected_uri)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class MetadataServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.service_account = ServiceAccountFactory()
        cls.remediation = RemediationFactory(
            service_account=cls.service_account,
            content_hash="abc123",
            source_pdf_uri=f"remediations/{cls.service_account.id}/abc123/test.pdf",
            original_filename="test.pdf",
            with_stored_file=True,
        )

    def setUp(self) -> None:
        self.adapter = create_autospec(PikePdfAdapter, spec_set=True)

    def test_run_returns_output_uri_and_records_completed_artifact(self) -> None:
        self.adapter.finalize.side_effect = fake_adapter_output(filename="test.pdf")

        result = MetadataService(adapter=self.adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        expected_uri = (
            f"remediations/{self.service_account.id}/abc123/"
            f"{self.remediation.id}/finalize_metadata/test.pdf"
        )
        self.assertEqual(result, expected_uri)
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.FINALIZE_METADATA)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, expected_uri)

    def test_run_calls_adapter_with_title_derived_from_original_filename(self) -> None:
        self.adapter.finalize.side_effect = fake_adapter_output(filename="test.pdf")

        MetadataService(adapter=self.adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        self.adapter.finalize.assert_called_once()
        call = self.adapter.finalize.call_args
        self.assertEqual(os.path.basename(call.args[0]), "test.pdf")
        self.assertEqual(call.kwargs["title"], "test")
        self.assertEqual(call.kwargs["lang"], "en-us")

    def test_run_falls_back_to_default_title_when_original_filename_blank(self) -> None:
        remediation = RemediationFactory(
            service_account=self.service_account,
            content_hash="def456",
            original_filename="",
            with_stored_file=True,
        )
        self.adapter.finalize.side_effect = fake_adapter_output(filename="test.pdf")

        MetadataService(adapter=self.adapter).run(remediation, pdf_uri=remediation.source_pdf_uri)

        self.assertEqual(self.adapter.finalize.call_args.kwargs["title"], DEFAULT_TITLE)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class FontRepairServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.service_account = ServiceAccountFactory()
        cls.remediation = RemediationFactory(
            service_account=cls.service_account,
            content_hash="abc123",
            source_pdf_uri=f"remediations/{cls.service_account.id}/abc123/test.pdf",
            with_stored_file=True,
        )

    def setUp(self) -> None:
        self.adapter = create_autospec(FontRepairPikePdfAdapter, spec_set=True)

    def test_run_returns_output_uri_and_records_completed_artifact(self) -> None:
        self.adapter.repair.side_effect = fake_adapter_output(filename="test.pdf")

        result = FontRepairService(adapter=self.adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        expected_uri = (
            f"remediations/{self.service_account.id}/abc123/{self.remediation.id}/"
            "font_repair/test.pdf"
        )
        self.assertEqual(result, expected_uri)
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.FONT_REPAIR)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, expected_uri)

    def test_run_calls_adapter_with_correct_args(self) -> None:
        self.adapter.repair.side_effect = fake_adapter_output(filename="test.pdf")

        FontRepairService(adapter=self.adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        self.adapter.repair.assert_called_once()
        self.assertEqual(os.path.basename(self.adapter.repair.call_args.args[0]), "test.pdf")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class LinkServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.service_account = ServiceAccountFactory()
        cls.remediation = RemediationFactory(
            service_account=cls.service_account,
            content_hash="abc123",
            source_pdf_uri=f"remediations/{cls.service_account.id}/abc123/test.pdf",
            with_stored_file=True,
        )

    def setUp(self) -> None:
        self.adapter = create_autospec(LinkPikePdfAdapter, spec_set=True)

    def test_run_returns_output_uri_and_records_completed_artifact(self) -> None:
        self.adapter.repair.side_effect = fake_adapter_output(filename="test.pdf")

        result = LinkService(adapter=self.adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        expected_uri = (
            f"remediations/{self.service_account.id}/abc123/{self.remediation.id}/link_tag/test.pdf"
        )
        self.assertEqual(result, expected_uri)
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.LINK_TAG)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, expected_uri)

    def test_run_calls_adapter_with_correct_args(self) -> None:
        self.adapter.repair.side_effect = fake_adapter_output(filename="test.pdf")

        LinkService(adapter=self.adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        self.adapter.repair.assert_called_once()
        self.assertEqual(os.path.basename(self.adapter.repair.call_args.args[0]), "test.pdf")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class AltTextServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.service_account = ServiceAccountFactory()
        cls.remediation = RemediationFactory(
            service_account=cls.service_account,
            content_hash="abc123",
            source_pdf_uri=f"remediations/{cls.service_account.id}/abc123/test.pdf",
            original_filename="test.pdf",
            with_stored_file=True,
        )

    def setUp(self) -> None:
        self.adapter = create_autospec(AltTextPikePdfAdapter, spec_set=True)
        self.client = create_autospec(ClaudeVisionClient, instance=True, spec_set=True)
        self.client.version = "test"

    def test_run_returns_output_uri_and_records_completed_artifact(self) -> None:
        self.adapter.collect_figures.return_value = []
        self.adapter.write_alt_text.side_effect = fake_adapter_output(filename="test.pdf")

        result = AltTextService(
            adapter=self.adapter, cache_service=CachedAltTextService(self.client)
        ).run(self.remediation, pdf_uri=self.remediation.source_pdf_uri)

        expected_uri = (
            f"remediations/{self.service_account.id}/abc123/{self.remediation.id}/alt_text/test.pdf"
        )
        self.assertEqual(result, expected_uri)
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.ALT_TEXT)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, expected_uri)

    @staticmethod
    def _figures(*images: bytes) -> list[FigureCandidate]:
        """Takes: each figure's image. Returns: figures on page 1, in that order."""
        return [
            FigureCandidate(
                ref=(0, fig_n), page_number=1, image_bytes=image, media_type="image/png"
            )
            for fig_n, image in enumerate(images)
        ]

    def test_run_asks_once_for_each_different_image(self) -> None:
        self.adapter.collect_figures.return_value = self._figures(b"a", b"bullet", b"bullet")
        self.adapter.write_alt_text.side_effect = fake_adapter_output(filename="test.pdf")
        self.client.describe.side_effect = [AltText("a red square"), AltText(is_decorative=True)]

        AltTextService(adapter=self.adapter, cache_service=CachedAltTextService(self.client)).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        self.assertEqual(
            self.client.describe.call_args_list,
            [call(image, media_type="image/png") for image in (b"a", b"bullet")],
        )
        write = self.adapter.write_alt_text.call_args
        self.assertEqual(os.path.basename(write.args[0]), "test.pdf")
        self.assertEqual(
            write.kwargs["alt_by_ref"],
            {
                (0, 0): AltText("a red square"),
                (0, 1): AltText(is_decorative=True),
                (0, 2): AltText(is_decorative=True),
            },
        )

    @patch.object(AltTextService, "MAX_DISTINCT_IMAGES", 2)
    def test_run_stops_asking_at_the_limit_of_distinct_images(self) -> None:
        self.adapter.collect_figures.return_value = self._figures(b"a", b"b", b"c", b"a")
        self.adapter.write_alt_text.side_effect = fake_adapter_output(filename="test.pdf")
        self.client.describe.side_effect = [AltText("one"), AltText("two")]

        AltTextService(adapter=self.adapter, cache_service=CachedAltTextService(self.client)).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        # The third image is left as it was; a repeat of an earlier one still gets its answer.
        self.assertEqual(
            self.adapter.write_alt_text.call_args.kwargs["alt_by_ref"],
            {(0, 0): AltText("one"), (0, 1): AltText("two"), (0, 3): AltText("one")},
        )
        self.assertEqual(self.client.describe.call_count, 2)

    def test_run_does_not_hide_a_figure_on_a_verdict_about_the_whole_page(self) -> None:
        self.adapter.collect_figures.return_value = [
            FigureCandidate(
                ref=(0, 0),
                page_number=1,
                image_bytes=b"page",
                media_type="image/png",
                is_page_render=True,
            )
        ]
        self.adapter.write_alt_text.side_effect = fake_adapter_output(filename="test.pdf")
        self.client.describe.return_value = AltText(is_decorative=True)

        AltTextService(adapter=self.adapter, cache_service=CachedAltTextService(self.client)).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        self.assertEqual(self.adapter.write_alt_text.call_args.kwargs["alt_by_ref"], {})

    def test_run_records_failed_artifact_and_continues_on_collect_figures_error(self) -> None:
        self.adapter.collect_figures.side_effect = AdapterError("boom")

        result = AltTextService(
            adapter=self.adapter, cache_service=CachedAltTextService(self.client)
        ).run(self.remediation, pdf_uri=self.remediation.source_pdf_uri)

        self.assertEqual(result, self.remediation.source_pdf_uri)
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.ALT_TEXT)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.FAILED)
        self.assertEqual(artifact.error, "boom")

    def test_run_skips_and_reports_only_the_figure_with_no_description(self) -> None:
        self.adapter.collect_figures.return_value = self._figures(b"a", b"b", b"a")
        self.adapter.write_alt_text.side_effect = fake_adapter_output(filename="test.pdf")
        no_description = NoDescriptionError("no text")
        self.client.describe.side_effect = [no_description, AltText("a red square")]
        error_logging = create_autospec(ErrorLoggingClient, instance=True, spec_set=True)

        AltTextService(
            adapter=self.adapter,
            cache_service=CachedAltTextService(self.client),
            error_logging=error_logging,
        ).run(self.remediation, pdf_uri=self.remediation.source_pdf_uri)

        alt_by_ref = self.adapter.write_alt_text.call_args.kwargs["alt_by_ref"]
        # The image with no answer isn't asked about, or reported, a second time.
        self.assertEqual(alt_by_ref, {(0, 1): AltText("a red square")})
        self.assertEqual(self.client.describe.call_count, 2)
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.ALT_TEXT)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        error_logging.report_exception.assert_called_once()
        self.assertIs(error_logging.report_exception.call_args.args[0], no_description)

    def test_run_records_failed_artifact_and_continues_on_describe_error(self) -> None:
        self.adapter.collect_figures.return_value = self._figures(b"a")
        self.client.describe.side_effect = AdapterError("rate limited")

        result = AltTextService(
            adapter=self.adapter, cache_service=CachedAltTextService(self.client)
        ).run(self.remediation, pdf_uri=self.remediation.source_pdf_uri)

        self.assertEqual(result, self.remediation.source_pdf_uri)
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.ALT_TEXT)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.FAILED)
        self.assertEqual(artifact.error, "rate limited")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ContentCheckServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.remediation = RemediationFactory(
            source_pdf_uri="remediations/test.pdf", with_stored_file=True
        )

    def setUp(self) -> None:
        self.adapter = create_autospec(ContentCheckPikePdfAdapter, spec_set=True)

    def test_run_returns_pdf_uri_and_records_completed_artifact_and_content_check(self) -> None:
        self.adapter.check.return_value = ["fix link text"]

        result = ContentCheckService(adapter=self.adapter).run(
            self.remediation, pdf_uri="remediations/test.pdf"
        )

        self.assertEqual(result, "remediations/test.pdf")
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.CONTENT_CHECK)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        content_check = RemediationContentCheck.objects.get(remediation=self.remediation)
        self.assertEqual(content_check.manual_review_items, ["fix link text"])

    def test_run_again_over_a_saved_row_replaces_it(self) -> None:
        RemediationContentCheckFactory(remediation=self.remediation, manual_review_items=["old"])
        self.adapter.check.return_value = ["new"]

        ContentCheckService(adapter=self.adapter).run(
            self.remediation, pdf_uri="remediations/test.pdf"
        )

        content_check = RemediationContentCheck.objects.get(remediation=self.remediation)
        self.assertEqual(content_check.manual_review_items, ["new"])

    def test_run_on_adapter_error_drops_the_list_an_earlier_delivery_saved(self) -> None:
        RemediationContentCheckFactory(remediation=self.remediation, manual_review_items=["old"])
        self.adapter.check.side_effect = AdapterError("boom")

        ContentCheckService(adapter=self.adapter).run(
            self.remediation, pdf_uri="remediations/test.pdf"
        )

        self.assertFalse(
            RemediationContentCheck.objects.filter(remediation=self.remediation).exists()
        )

    def test_run_on_adapter_error_does_not_create_a_content_check_row(self) -> None:
        adapter = create_autospec(ContentCheckPikePdfAdapter, spec_set=True)
        adapter.check.side_effect = AdapterError("boom")

        ContentCheckService(adapter=adapter).run(self.remediation, pdf_uri="remediations/test.pdf")

        self.assertFalse(
            RemediationContentCheck.objects.filter(remediation=self.remediation).exists()
        )


# Every step whose `run()` is "call one adapter method, persist/return a URI" — shared by
# the adapter-error and already-completed tests below.
SINGLE_ADAPTER_STEPS = [
    (
        "page_orientation",
        PageOrientationService,
        TesseractAdapter,
        "turn_upright",
        RemediationArtifact.Step.PAGE_ORIENTATION,
    ),
    ("ocr", OCRService, OpenDataLoaderAdapter, "extract", RemediationArtifact.Step.OCR),
    (
        "font_repair",
        FontRepairService,
        FontRepairPikePdfAdapter,
        "repair",
        RemediationArtifact.Step.FONT_REPAIR,
    ),
    (
        "metadata",
        MetadataService,
        PikePdfAdapter,
        "finalize",
        RemediationArtifact.Step.FINALIZE_METADATA,
    ),
    (
        "link",
        LinkService,
        LinkPikePdfAdapter,
        "repair",
        RemediationArtifact.Step.LINK_TAG,
    ),
    (
        "content_check",
        ContentCheckService,
        ContentCheckPikePdfAdapter,
        "check",
        RemediationArtifact.Step.CONTENT_CHECK,
    ),
]


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class StepContinuesOnAdapterErrorTests(TestCase):
    """One shared proof of ADR 0013's "a failed step doesn't abort the pipeline" contract,
    for every step whose `run()` is "call one adapter method, hand back `pdf_uri` unchanged
    on failure"
    """

    @classmethod
    def setUpTestData(cls) -> None:
        cls.remediation = RemediationFactory(source_pdf_uri="remediations/test.pdf")

    @parameterized.expand(SINGLE_ADAPTER_STEPS)
    def test_run_continues_on_adapter_error(
        self, _name, service_cls, adapter_cls, mock_method_name, step
    ) -> None:
        assert_step_continues_on_adapter_error(
            self,
            service_cls=service_cls,
            adapter_cls=adapter_cls,
            mock_method_name=mock_method_name,
            step=step,
            remediation=self.remediation,
            pdf_uri="remediations/test.pdf",
        )


class StepReportsToInjectedErrorLoggingTests(SimpleTestCase):
    @parameterized.expand(SINGLE_ADAPTER_STEPS)
    def test_report_exception_uses_the_injected_client(
        self, _name, service_cls, _adapter_cls, _mock_method_name, step
    ) -> None:
        error_logging = create_autospec(ErrorLoggingClient, instance=True, spec_set=True)
        remediation = RemediationFactory.build()
        exc = ValueError("boom")

        service_cls(error_logging=error_logging).report_exception(exc, remediation)

        error_logging.report_exception.assert_called_once_with(
            exc, tags={"step": step.value, "remediation_id": str(remediation.id)}
        )


class StepSkipsWhenAlreadyCompletedTests(TestCase):
    """ADR 0019 — a redelivered task never re-runs a step that already completed."""

    @parameterized.expand(
        [
            *SINGLE_ADAPTER_STEPS,
            (
                "alt_text",
                AltTextService,
                AltTextPikePdfAdapter,
                "collect_figures",
                RemediationArtifact.Step.ALT_TEXT,
            ),
        ]
    )
    def test_run_returns_prior_output_without_calling_adapter(
        self, _name, service_cls, adapter_cls, mock_method_name, step
    ) -> None:
        remediation = RemediationFactory()
        RemediationArtifactFactory(
            remediation=remediation,
            step=step,
            status=RemediationArtifact.StepStatus.COMPLETED,
            output_uri="remediations/prior.pdf",
        )
        adapter = create_autospec(adapter_cls, spec_set=True)
        collaborators = {"adapter": adapter}
        if service_cls is AltTextService:
            client = create_autospec(ClaudeVisionClient, instance=True, spec_set=True)
            client.version = "test"
            collaborators["cache_service"] = CachedAltTextService(client)

        result = service_cls(**collaborators).run(remediation, pdf_uri="remediations/test.pdf")

        self.assertEqual(result, "remediations/prior.pdf")
        getattr(adapter, mock_method_name).assert_not_called()
        self.assertEqual(remediation.artifacts.filter(step=step).count(), 1)


class S3StorageIntegrationTests(TestCase):
    """Exercises the real `storages.backends.s3.S3Storage` class (not a stand-in) against
    moto's simulated S3 API — django-storages' own test suite uses moto for exactly this
    (see its `tox.ini`). `S3Storage` doesn't implement `.path()` either (confirmed by
    reading its source — it inherits the base `Storage.path()`, which raises), so these
    already prove the rework avoids depending on `.path()` — a separate `NoPathStorage`
    stand-in would only duplicate that, with weaker fidelity (a hand-rolled in-memory
    class instead of the real backend's actual `save()`/`open()`/`exists()` behavior).
    One test per distinct code shape in `services.py` (read-only, verification,
    write-with-one-adapter, write-with-two-collaborators) — the ones left out
    (`FontRepairService`/`MetadataService`/`LinkService`) are structurally identical to
    `OCRService` here (one adapter call, write an output file).
    """

    def setUp(self) -> None:
        self.mock_aws = mock_aws()
        self.mock_aws.start()
        self.addCleanup(self.mock_aws.stop)

        bucket_name = "dice-test-bucket"
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=bucket_name)

        storage_override = override_settings(
            STORAGES={
                "default": {
                    "BACKEND": "storages.backends.s3.S3Storage",
                    "OPTIONS": {"bucket_name": bucket_name, "region_name": "us-east-1"},
                }
            }
        )
        storage_override.enable()
        self.addCleanup(storage_override.disable)

        self.remediation = RemediationFactory(
            source_pdf_uri="remediations/test.pdf", with_stored_file=True
        )

    def test_read_only_step_round_trips_through_real_s3storage(self) -> None:
        adapter = create_autospec(ContentCheckPikePdfAdapter, spec_set=True)
        adapter.check.return_value = []

        result = ContentCheckService(adapter=adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        self.assertEqual(result, self.remediation.source_pdf_uri)
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.CONTENT_CHECK)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)

    def test_verification_step_round_trips_through_real_s3storage(self) -> None:
        adapter = create_autospec(VeraPDFAdapter, spec_set=True)
        adapter.validate.return_value = VerificationOutcome(
            is_compliant=False, failed_rules=[], verapdf_version="1.30.2"
        )

        result = PrecheckService(adapter=adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        self.assertEqual(result, self.remediation.source_pdf_uri)
        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.PRECHECK)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)

    def test_two_collaborator_step_round_trips_through_real_s3storage(self) -> None:
        adapter = create_autospec(AltTextPikePdfAdapter, spec_set=True)
        client = create_autospec(ClaudeVisionClient, instance=True, spec_set=True)
        client.version = "test"
        adapter.collect_figures.return_value = []
        adapter.write_alt_text.side_effect = fake_adapter_output(filename="test.pdf")

        result = AltTextService(adapter=adapter, cache_service=CachedAltTextService(client)).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.ALT_TEXT)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, result)

    def test_ocr_step_round_trips_through_real_s3storage(self) -> None:
        adapter = create_autospec(OpenDataLoaderAdapter, spec_set=True)
        adapter.extract.side_effect = fake_adapter_output(filename="test.pdf")

        result = OCRService(adapter=adapter).run(
            self.remediation, pdf_uri=self.remediation.source_pdf_uri
        )

        artifact = self.remediation.artifacts.get(step=RemediationArtifact.Step.OCR)
        self.assertEqual(artifact.status, RemediationArtifact.StepStatus.COMPLETED)
        self.assertEqual(artifact.output_uri, result)
        with default_storage.open(result) as f:
            self.assertEqual(f.read(), b"%PDF-1.4 repaired")

    def test_persist_output_overwrites_in_place_rather_than_suffixing(self) -> None:
        """Proves `persist_output`'s delete-then-save fix actually holds against a real
        `S3Storage`, not just `FileSystemStorage` — this is the exact bug ADR 0018's fix
        addresses. Calls `persist_output` directly rather than through a full `run()`:
        running the same step twice for one remediation hits a separate, not-yet-fixed
        idempotency gap tracked for Phase C (a real `IntegrityError` on the artifact's
        unique constraint) — a different concern from whether storage itself overwrites.
        """
        service = OCRService(adapter=create_autospec(OpenDataLoaderAdapter, spec_set=True))
        dest_uri = f"{service.construct_output_dir(self.remediation)}test.pdf"
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(b"first version")
            f.flush()
            first_uri = service.persist_output(f.name, dest_uri)

        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(b"second version")
            f.flush()
            second_uri = service.persist_output(f.name, dest_uri)

        self.assertEqual(first_uri, second_uri)
        with default_storage.open(second_uri) as f:
            self.assertEqual(f.read(), b"second version")


class MarkStatusConnectionRetryTests(TransactionTestCase):
    """`TransactionTestCase` so the service isn't inside an atomic block, which is when the
    retry is allowed to swap the connection.
    """

    def setUp(self) -> None:
        self.remediation = RemediationFactory()
        self.service = ArtifactService()
        self.service.step = RemediationArtifact.Step.OCR

    @patch("common.db.drop_connection_if_safe", autospec=True, spec_set=True, return_value=True)
    @patch.object(RemediationArtifact.objects, "update_or_create", autospec=True, spec_set=True)
    def test_mark_completed_retries_once_after_lost_connection(
        self, mock_upsert, mock_drop
    ) -> None:
        mock_upsert.side_effect = [
            OperationalError("terminating connection due to administrator command"),
            (RemediationArtifactFactory.build(), True),
        ]

        self.service.mark_completed(self.remediation, "local:///tmp/out.pdf")

        self.assertEqual(mock_upsert.call_count, 2)
        mock_drop.assert_called_once_with()

    @patch("common.db.drop_connection_if_safe", autospec=True, spec_set=True, return_value=True)
    @patch.object(
        RemediationArtifact.objects,
        "update_or_create",
        autospec=True,
        spec_set=True,
        side_effect=OperationalError("terminating connection"),
    )
    def test_mark_completed_raises_if_retry_also_fails(self, mock_upsert, mock_drop) -> None:
        with self.assertRaises(OperationalError):
            self.service.mark_completed(self.remediation, "local:///tmp/out.pdf")

        self.assertEqual(mock_upsert.call_count, 2)

    @patch("common.db.drop_connection_if_safe", autospec=True, spec_set=True, return_value=True)
    @patch.object(Remediation, "save", autospec=True, spec_set=True)
    def test_run_level_status_write_retries_once_after_lost_connection(
        self, mock_save, mock_drop
    ) -> None:
        mock_save.side_effect = [OperationalError("terminating connection"), None]

        RemediationService().mark_error(self.remediation, "boom", final_output_uri="")

        self.assertEqual(mock_save.call_count, 2)
        mock_drop.assert_called_once_with()
        self.assertEqual(self.remediation.status, Remediation.JobStatus.ERROR)


class MarkStatusInsideTransactionTests(TestCase):
    """`TestCase` wraps each test in a transaction, so a lost connection can't be swapped
    and the error must surface instead of being retried.
    """

    @patch.object(
        RemediationArtifact.objects,
        "update_or_create",
        autospec=True,
        spec_set=True,
        side_effect=OperationalError("terminating connection"),
    )
    def test_mark_completed_does_not_retry_inside_a_transaction(self, mock_upsert) -> None:
        service = ArtifactService()
        service.step = RemediationArtifact.Step.OCR

        with self.assertRaises(OperationalError):
            service.mark_completed(RemediationFactory(), "local:///tmp/out.pdf")

        mock_upsert.assert_called_once()

from __future__ import annotations

from types import SimpleNamespace

import factory
from django.core.files.uploadedfile import SimpleUploadedFile

from accounts.tests.factories import ServiceAccountFactory
from remediation.adapters.verification.severity import Severity
from remediation.models import (
    PipelineConfig,
    Remediation,
    RemediationArtifact,
    RemediationCallback,
    RemediationContentCheck,
    VerificationResult,
)
from remediation.tests.helpers import write_fake_pdf


class RemediationFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Remediation

    class Params:
        # Opt-in: RemediationFactory(with_stored_file=True) also writes real bytes to
        # default_storage at source_pdf_uri. Needed by any test exercising a step's
        # run(), since ArtifactService.local_input_copy performs a real storage read
        with_stored_file = factory.Trait(
            _stored_file=factory.PostGeneration(
                lambda obj, create, extracted, **kwargs: (
                    write_fake_pdf(obj.source_pdf_uri) if create else None
                )
            )
        )

    service_account = factory.SubFactory(ServiceAccountFactory)
    source_pdf_uri = factory.Sequence(lambda n: f"local:///tmp/document-{n}.pdf")
    content_hash = factory.Sequence(lambda n: f"hash-{n}")


class RemediationArtifactFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = RemediationArtifact

    remediation = factory.SubFactory(RemediationFactory)
    step = factory.Iterator(RemediationArtifact.Step.values)
    status = factory.Iterator(RemediationArtifact.StepStatus.values)


class FailedRuleFactory(factory.DictFactory):
    """One `VerificationResult.failed_rules` entry, matching the dict shape
    `VerificationService.run` writes (simplify_vera_printouts). A plain `DictFactory` since
    `failed_rules` is JSON data, not a model — `VerificationResultFactory(failed_rules=[
    FailedRuleFactory(), FailedRuleFactory(severity=Severity.CRITICAL.value)])`.
    """

    clause = "7.21"
    test_number = "7"
    description = "font missing CIDSet entries"
    failed_checks = 1
    severity = Severity.MINOR.value


class VerificationResultFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = VerificationResult

    remediation = factory.SubFactory(RemediationFactory)
    step = factory.Iterator([RemediationArtifact.Step.PRECHECK, RemediationArtifact.Step.POSTCHECK])
    is_compliant = factory.Faker("boolean")
    verapdf_version = "1.30.2"
    failed_rules = factory.LazyFunction(list)


class RemediationContentCheckFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = RemediationContentCheck

    remediation = factory.SubFactory(RemediationFactory)
    manual_review_items = factory.LazyFunction(list)


class RemediationCallbackFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = RemediationCallback

    remediation = factory.SubFactory(RemediationFactory)
    callback_url = factory.Sequence(lambda n: f"https://example.com/webhook/{n}")


class PipelineConfigFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = PipelineConfig

    retry_floor_version = ""


class PdfUploadFactory(factory.Factory):
    class Meta:
        model = SimpleUploadedFile

    name = "test.pdf"
    content = b"%PDF-1.4 fake content"
    content_type = "application/pdf"


class ClaudeReplyFactory(factory.Factory):
    """The parts of an Anthropic `Message` that `ClaudeVisionClient` reads."""

    class Meta:
        model = SimpleNamespace

    content = factory.LazyFunction(lambda: [SimpleNamespace(type="text", text="A red square.")])
    stop_reason = "end_turn"

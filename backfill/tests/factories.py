import hashlib
from typing import Any
from uuid import uuid4

import factory
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

from accounts.tests.factories import ServiceAccountFactory
from backfill.models import BackfillRow
from remediation.models import SHA256_HEX_LENGTH, Remediation
from remediation.tests.factories import RemediationFactory


class BackfillRowFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = BackfillRow

    manifest_sha256 = "a" * SHA256_HEX_LENGTH
    service_account = factory.SubFactory(ServiceAccountFactory)
    sequence = factory.Sequence(lambda n: n + 1)
    file_source_key = factory.LazyAttribute(lambda row: f"files/document-{row.sequence}.pdf")


class ExportableRemediationFactory(RemediationFactory):
    """A finished `Remediation` whose original and final PDFs really are in `default_storage`
    at the ADR 0008 paths, and whose `content_hash` is the SHA-256 of the original's bytes
    (the export checks that).

    `original_bytes` and `final_bytes` set what is stored. `has_final=False` leaves out the
    final file, as for an `error` result. They are not model fields: `_create` takes them out.
    """

    original_bytes = b"%PDF-1.4 original"
    final_bytes = b"%PDF-1.4 final"
    has_final = True

    id = factory.LazyFunction(uuid4)
    status = Remediation.JobStatus.COMPLIANT
    original_filename = "document.pdf"
    pipeline_version = factory.LazyFunction(lambda: settings.PIPELINE_VERSION)
    content_hash = factory.LazyAttribute(
        lambda remediation: hashlib.sha256(remediation.original_bytes).hexdigest()
    )
    source_pdf_uri = factory.LazyAttribute(
        lambda remediation: (
            f"remediations/{remediation.service_account.id}/{remediation.content_hash}/{remediation.original_filename}"
        )
    )
    final_output_uri = factory.LazyAttribute(
        lambda remediation: (
            f"remediations/{remediation.service_account.id}/{remediation.content_hash}/{remediation.id}/postcheck/"
            f"{remediation.original_filename}"
            if remediation.has_final
            else ""
        )
    )

    @classmethod
    def _create(
        cls,
        model_class: type[Remediation],
        *args: Any,
        original_bytes: bytes,
        final_bytes: bytes,
        has_final: bool,
        **kwargs: Any,
    ) -> Remediation:
        created = super()._create(model_class, *args, **kwargs)
        cls._store(created.source_pdf_uri, original_bytes)
        if has_final:
            cls._store(created.final_output_uri, final_bytes)
        return created

    @staticmethod
    def _store(uri: str, content: bytes) -> None:
        # The original's path is the same for every attempt on one document (ADR 0008).
        if not default_storage.exists(uri):
            default_storage.save(uri, ContentFile(content))

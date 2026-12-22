import factory

from accounts.tests.factories import ServiceAccountFactory
from backfill.models import BackfillRow
from remediation.models import SHA256_HEX_LENGTH


class BackfillRowFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = BackfillRow

    manifest_sha256 = "a" * SHA256_HEX_LENGTH
    service_account = factory.SubFactory(ServiceAccountFactory)
    sequence = factory.Sequence(lambda n: n + 1)
    file_source_key = factory.LazyAttribute(lambda row: f"files/document-{row.sequence}.pdf")

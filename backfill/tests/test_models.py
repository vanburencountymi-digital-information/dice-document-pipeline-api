from __future__ import annotations

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import SimpleTestCase, TestCase
from parameterized import parameterized

from backfill.models import BackfillRow, BackfillRowStatus
from backfill.tests.factories import BackfillRowFactory
from remediation.models import (
    SHA256_HEX_LENGTH,
    URI_MAX_LENGTH,
    Remediation,
    RemediationArtifact,
)
from remediation.tests.factories import RemediationFactory


class BackfillRowTests(TestCase):
    def test_a_new_row_is_pending(self) -> None:
        row = BackfillRowFactory()

        self.assertEqual(row.status, BackfillRowStatus.PENDING)

    def test_a_manifest_cannot_have_the_same_sequence_twice(self) -> None:
        first = BackfillRowFactory(sequence=1)

        with self.assertRaises(IntegrityError), transaction.atomic():
            BackfillRowFactory(sequence=1, manifest_sha256=first.manifest_sha256)

    def test_two_manifests_can_both_use_sequence_1(self) -> None:
        BackfillRowFactory(sequence=1, manifest_sha256="a" * SHA256_HEX_LENGTH)

        BackfillRowFactory(sequence=1, manifest_sha256="b" * SHA256_HEX_LENGTH)

        self.assertEqual(BackfillRow.objects.count(), 2)

    def test_rows_come_back_in_sequence_order(self) -> None:
        BackfillRowFactory(sequence=3)
        BackfillRowFactory(sequence=1)
        BackfillRowFactory(sequence=2)

        sequences = list(BackfillRow.objects.values_list("sequence", flat=True))

        self.assertEqual(sequences, [1, 2, 3])

    def test_a_row_cannot_be_done_without_a_remediation(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            BackfillRowFactory(status=BackfillRowStatus.DONE, remediation=None)

    def test_a_done_row_with_a_remediation_is_allowed(self) -> None:
        row = BackfillRowFactory(status=BackfillRowStatus.DONE, remediation=RemediationFactory())

        self.assertEqual(row.status, BackfillRowStatus.DONE)

    def test_a_remediation_with_a_backfill_row_cannot_be_deleted(self) -> None:
        remediation = RemediationFactory()
        BackfillRowFactory(status=BackfillRowStatus.DONE, remediation=remediation)

        with self.assertRaises(ProtectedError):
            remediation.delete()


class StoredLengthTests(SimpleTestCase):
    """The same kind of value must have the same limit in every table that stores it."""

    @parameterized.expand(
        [
            (
                "file locations",
                URI_MAX_LENGTH,
                [
                    (BackfillRow, "file_source_key"),
                    (Remediation, "source_pdf_uri"),
                    (Remediation, "final_output_uri"),
                    (RemediationArtifact, "output_uri"),
                ],
            ),
            (
                "sha256 hex digests",
                SHA256_HEX_LENGTH,
                [
                    (BackfillRow, "manifest_sha256"),
                    (BackfillRow, "content_hash"),
                    (Remediation, "content_hash"),
                ],
            ),
        ]
    )
    def test_fields_share_one_limit(self, _name: str, expected: int, fields: list) -> None:
        limits = {model._meta.get_field(name).max_length for model, name in fields}

        self.assertEqual(limits, {expected})

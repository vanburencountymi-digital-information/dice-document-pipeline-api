from __future__ import annotations

from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase
from parameterized import parameterized

from remediation.models import (
    SHA256_HEX,
    SHA256_HEX_LENGTH,
    CachedAltText,
    PipelineConfig,
    Remediation,
    RemediationSource,
)
from remediation.tests.factories import PipelineConfigFactory, RemediationFactory


class RemediationTests(TestCase):
    def test_pipeline_version_defaults_to_blank(self) -> None:
        remediation = RemediationFactory()

        self.assertEqual(remediation.pipeline_version, "")

    def test_source_defaults_to_api(self) -> None:
        remediation = RemediationFactory()

        remediation.refresh_from_db()
        self.assertEqual(remediation.source, RemediationSource.API)

    def test_source_can_be_bulk_import(self) -> None:
        remediation = RemediationFactory(source=RemediationSource.BULK_IMPORT)

        remediation.refresh_from_db()
        # The literal on purpose: it is the value stored in the database, which must not change.
        self.assertEqual(remediation.source, "bulk_import")


class PipelineConfigTests(TestCase):
    def test_save_always_uses_pk_1(self) -> None:
        config = PipelineConfig(retry_floor_version="1.0.0")

        config.save()

        self.assertEqual(config.pk, 1)

    def test_saving_a_second_instance_overwrites_the_singleton_row(self) -> None:
        PipelineConfigFactory(retry_floor_version="1.0.0")

        PipelineConfig(retry_floor_version="2.0.0").save()

        self.assertEqual(PipelineConfig.objects.count(), 1)
        self.assertEqual(PipelineConfig.objects.get().retry_floor_version, "2.0.0")


class CachedAltTextTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.service_account = RemediationFactory().service_account

    @parameterized.expand(
        [
            ("says_nothing", {}),
            ("empty_but_not_marked_decorative", {"is_decorative": False}),
            ("decorative_with_text", {"is_decorative": True, "alt_text": "a seal"}),
        ]
    )
    def test_refuses_a_row_that_is_not_clearly_one_thing(self, _name, fields) -> None:
        with self.assertRaises(IntegrityError):
            CachedAltText.objects.create(
                service_account=self.service_account,
                image_hash="a" * 64,
                client_version="v",
                **fields,
            )


class RemediationIsFinishedTests(SimpleTestCase):
    @parameterized.expand(
        [
            (status, status in Remediation.FINISHED_STATUSES)
            for status in Remediation.JobStatus.values
        ]
    )
    def test_only_a_finished_status_counts(self, status: str, expected: bool) -> None:
        self.assertIs(Remediation(status=status).is_finished, expected)


class Sha256PatternTests(SimpleTestCase):
    def test_it_matches_exactly_a_sha256_in_hex(self) -> None:
        self.assertTrue(SHA256_HEX.fullmatch("a" * SHA256_HEX_LENGTH))
        self.assertTrue(SHA256_HEX.fullmatch("A" * SHA256_HEX_LENGTH))
        self.assertFalse(SHA256_HEX.fullmatch("a" * (SHA256_HEX_LENGTH + 1)))
        self.assertFalse(SHA256_HEX.fullmatch("g" * SHA256_HEX_LENGTH))

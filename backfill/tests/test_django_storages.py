from unittest.mock import MagicMock

import boto3
from botocore.exceptions import ClientError, EndpointConnectionError
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings
from moto import mock_aws
from parameterized import parameterized

from backfill.adapters.base import FileReadError
from backfill.adapters.django_storages import (
    REQUIRED_SETTING_NAMES,
    SETTING_NAMES,
    S3Adapter,
)
from backfill.tests.helpers import HOSTILE_KEYS

S3_SETTINGS = {
    "BACKFILL_S3_BUCKET_NAME": "source-bucket",
    "BACKFILL_S3_ENDPOINT_URL": "https://s3.amazonaws.com",
    "BACKFILL_S3_ACCESS_KEY": "read-only-key",
    "BACKFILL_S3_SECRET_KEY": "read-only-secret",
    "BACKFILL_S3_REGION_NAME": "us-east-1",
}


@override_settings(**S3_SETTINGS)
class S3AdapterTests(SimpleTestCase):
    def setUp(self) -> None:
        mock = mock_aws()
        mock.start()
        self.addCleanup(mock.stop)
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket="source-bucket")
        client.put_object(Bucket="source-bucket", Key="uploads/a.pdf", Body=b"%PDF-a")

    def test_reads_a_key_from_the_source_bucket(self) -> None:
        with S3Adapter().open("uploads/a.pdf") as handle:
            self.assertEqual(handle.read(), b"%PDF-a")

    @parameterized.expand(HOSTILE_KEYS)
    def test_refuses_hostile_keys_before_touching_the_bucket(self, _name: str, key: str) -> None:
        storage = MagicMock()
        with self.assertRaises(FileReadError):
            S3Adapter(storage=storage).open(key)
        storage.open.assert_not_called()

    def test_missing_key_raises_a_short_reason(self) -> None:
        with self.assertRaises(FileReadError) as caught:
            S3Adapter().open("uploads/missing.pdf")
        self.assertIn("not found", str(caught.exception))

    def test_other_storage_errors_become_short_reasons_without_the_raw_dump(self) -> None:
        storage = MagicMock()
        storage.open.side_effect = EndpointConnectionError(
            endpoint_url="https://account-id.r2.example.com/source-bucket"
        )
        with self.assertRaises(FileReadError) as caught:
            S3Adapter(storage=storage).open("uploads/a.pdf")
        self.assertNotIn("r2.example.com", str(caught.exception))
        self.assertNotIn("account-id", str(caught.exception))

    def test_a_missing_bucket_does_not_leak_its_name_or_endpoint(self) -> None:
        with (
            override_settings(BACKFILL_S3_BUCKET_NAME="some-other-bucket"),
            self.assertRaises(FileReadError) as caught,
        ):
            S3Adapter().open("uploads/a.pdf")
        self.assertNotIn("some-other-bucket", str(caught.exception))
        self.assertNotIn("amazonaws", str(caught.exception))

    def test_a_failure_while_downloading_the_body_is_a_short_reason(self) -> None:
        # django-storages only checks the object exists on open; the body downloads on read.
        body = MagicMock()
        body.read.side_effect = EndpointConnectionError(
            endpoint_url="https://account-id.r2.example.com/source-bucket"
        )
        body.__enter__.return_value = body
        storage = MagicMock()
        storage.open.return_value = body
        with self.assertRaises(FileReadError) as caught:
            S3Adapter(storage=storage).open("uploads/a.pdf")
        self.assertNotIn("r2.example.com", str(caught.exception))
        body.__exit__.assert_called_once()

    def test_an_unrelated_error_is_not_turned_into_a_read_error(self) -> None:
        storage = MagicMock()
        storage.open.side_effect = RuntimeError("a bug, not a storage failure")
        with self.assertRaises(RuntimeError):
            S3Adapter(storage=storage).open("uploads/a.pdf")

    def test_a_refused_read_reports_only_the_error_code(self) -> None:
        storage = MagicMock()
        storage.open.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "bucket source-bucket at s3.example"}},
            "GetObject",
        )
        with self.assertRaises(FileReadError) as caught:
            S3Adapter(storage=storage).open("uploads/a.pdf")
        self.assertEqual(str(caught.exception), "Source bucket refused the read (AccessDenied).")

    @parameterized.expand([(name,) for name in sorted(REQUIRED_SETTING_NAMES)])
    def test_refuses_to_start_when_a_setting_is_missing(self, setting: str) -> None:
        with (
            override_settings(**{setting: ""}),
            self.assertRaises(ImproperlyConfigured) as caught,
        ):
            S3Adapter()
        self.assertIn(setting, str(caught.exception))

    def test_the_adapter_reads_every_backfill_s3_setting_and_only_those(self) -> None:
        # Fails if a `BACKFILL_S3_*` setting is added to settings.py but not to the adapter
        # (it would be silently ignored), or the other way round.
        in_settings = {name for name in dir(settings) if name.startswith("BACKFILL_S3_")}
        self.assertEqual(in_settings, set(SETTING_NAMES))

    def test_never_falls_back_to_the_production_bucket_settings(self) -> None:
        with (
            override_settings(
                BACKFILL_S3_BUCKET_NAME="",
                S3_BUCKET_NAME="prod-bucket",
                S3_ACCESS_KEY="prod-key",
                S3_SECRET_KEY="prod-secret",
            ),
            self.assertRaises(ImproperlyConfigured),
        ):
            S3Adapter()

    def test_name(self) -> None:
        self.assertEqual(S3Adapter().name, "S3 Adapter")

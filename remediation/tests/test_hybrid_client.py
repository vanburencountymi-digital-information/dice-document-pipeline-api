from unittest.mock import patch

import httpx
from django.test import SimpleTestCase, override_settings
from parameterized import parameterized

from remediation.hybrid_client import (
    HybridServerNotReady,
    OpenDataLoaderHybridClient,
    ocr_is_enabled,
    wait_for_ocr,
)

HEALTH_URL = "http://ocr:5002/health"


class OpenDataLoaderHybridClientTests(SimpleTestCase):
    def setUp(self) -> None:
        self.client = OpenDataLoaderHybridClient("http://ocr:5002/")

    @patch("remediation.hybrid_client.time", autospec=True)
    @patch("remediation.hybrid_client.httpx.get", autospec=True)
    def test_returns_once_health_answers_200(self, mock_get, mock_time) -> None:
        mock_get.return_value = httpx.Response(200)
        mock_time.monotonic.return_value = 0

        self.client.wait_until_ready(timeout=60, poll_interval=5)

        mock_get.assert_called_once_with(HEALTH_URL, timeout=5.0)
        mock_time.sleep.assert_not_called()

    @parameterized.expand(
        [
            ("connection_error", httpx.ConnectError("refused")),
            ("not_ok_status", httpx.Response(503)),
        ]
    )
    @patch("remediation.hybrid_client.time", autospec=True)
    @patch("remediation.hybrid_client.httpx.get", autospec=True)
    def test_keeps_polling_until_ready(self, _name, first_result, mock_get, mock_time) -> None:
        mock_get.side_effect = [first_result, httpx.Response(200)]
        mock_time.monotonic.return_value = 0

        self.client.wait_until_ready(timeout=60, poll_interval=5)

        self.assertEqual(mock_get.call_count, 2)
        mock_time.sleep.assert_called_once_with(5)

    @patch("remediation.hybrid_client.time", autospec=True)
    @patch("remediation.hybrid_client.httpx.get", autospec=True)
    def test_raises_when_not_ready_before_timeout(self, mock_get, mock_time) -> None:
        mock_get.side_effect = httpx.ConnectError("refused")
        mock_time.monotonic.side_effect = [0, 30, 61]

        with self.assertRaises(HybridServerNotReady):
            self.client.wait_until_ready(timeout=60, poll_interval=5)

        self.assertEqual(mock_time.sleep.call_count, 1)


class OcrSettingsHelperTests(SimpleTestCase):
    """The one place the commands ask "is OCR on?" and "wait for it"."""

    @parameterized.expand(
        [
            ("on_with_url", True, "http://ocr:5002", True),
            ("off", False, "http://ocr:5002", False),
            ("on_without_url", True, "", False),
            ("off_without_url", False, "", False),
        ]
    )
    def test_ocr_is_enabled_only_when_switched_on_and_a_server_is_set(
        self, _name, run_ocr, url, expected
    ) -> None:
        with override_settings(RUN_OCR=run_ocr, OPENDATALOADER_HYBRID_URL=url):
            self.assertIs(ocr_is_enabled(), expected)

    @override_settings(
        OPENDATALOADER_HYBRID_URL="http://ocr:5002",
        OCR_READY_TIMEOUT_SECONDS=600,
        OCR_READY_POLL_SECONDS=5,
    )
    @patch("remediation.hybrid_client.OpenDataLoaderHybridClient", autospec=True)
    def test_wait_for_ocr_uses_the_server_and_timeouts_from_settings(self, mock_client_cls) -> None:
        wait_for_ocr()

        mock_client_cls.assert_called_once_with("http://ocr:5002")
        mock_client_cls.return_value.wait_until_ready.assert_called_once_with(
            timeout=600, poll_interval=5
        )

    @override_settings(OPENDATALOADER_HYBRID_URL="http://ocr:5002")
    @patch("remediation.hybrid_client.OpenDataLoaderHybridClient", autospec=True)
    def test_wait_for_ocr_lets_a_server_that_never_comes_up_raise(self, mock_client_cls) -> None:
        mock_client_cls.return_value.wait_until_ready.side_effect = HybridServerNotReady("down")

        with self.assertRaises(HybridServerNotReady):
            wait_for_ocr()

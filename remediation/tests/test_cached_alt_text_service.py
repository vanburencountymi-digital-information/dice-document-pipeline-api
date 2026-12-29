import hashlib
from unittest.mock import create_autospec, patch

from django.db import OperationalError
from django.test import TestCase
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from remediation.adapters.alt_text.claude_vision import ClaudeVisionClient
from remediation.adapters.base import AltText, FigureCandidate, NoDescriptionError
from remediation.models import CachedAltText
from remediation.services.cached_alt_text_service import CachedAltTextService
from remediation.tests.factories import RemediationFactory

FIRST, SECOND = AltText("first"), AltText("second")
DECORATIVE = AltText(is_decorative=True)


class CachedAltTextServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.remediation = RemediationFactory(service_account=ServiceAccountFactory())
        cls.same_account = RemediationFactory(service_account=cls.remediation.service_account)
        cls.other_account = RemediationFactory(service_account=ServiceAccountFactory())

    def setUp(self) -> None:
        self.client = create_autospec(ClaudeVisionClient, instance=True, spec_set=True)
        self.client.version = "model-a"
        self.client.describe.side_effect = [FIRST, SECOND]
        self.service = CachedAltTextService(self.client)

    @staticmethod
    def _figure(image: bytes = b"seal", **kwargs) -> FigureCandidate:
        return FigureCandidate(
            ref=(0, 0), page_number=2, image_bytes=image, media_type="image/png", **kwargs
        )

    def _describe(self, remediation, figure=None) -> AltText:
        return self.service.describe(remediation, figure or self._figure())

    def test_describe_asks_the_client_and_saves_the_answer(self) -> None:
        answer = self._describe(self.remediation)

        self.assertEqual(answer, FIRST)
        self.client.describe.assert_called_once_with(b"seal", media_type="image/png")
        saved = CachedAltText.objects.get()
        self.assertEqual(saved.service_account, self.remediation.service_account)
        self.assertEqual((saved.alt_text, saved.is_decorative), ("first", False))

    def test_describe_reuses_the_answer_within_the_same_account(self) -> None:
        self._describe(self.remediation)

        self.assertEqual(self._describe(self.same_account), FIRST)
        self.assertEqual(self.client.describe.call_count, 1)

    def test_describe_reuses_a_decorative_answer(self) -> None:
        self.client.describe.side_effect = [DECORATIVE, SECOND]
        self._describe(self.remediation)

        self.assertEqual(self._describe(self.same_account), DECORATIVE)
        self.assertEqual(self.client.describe.call_count, 1)

    def test_describe_never_shares_an_answer_between_accounts(self) -> None:
        self._describe(self.remediation)

        self.assertEqual(self._describe(self.other_account), SECOND)

    @parameterized.expand(
        [("another_image", b"logo", "model-a"), ("new_version", b"seal", "model-b")]
    )
    def test_describe_asks_again_for(self, _name, image, version) -> None:
        self._describe(self.remediation)
        self.client.version = version

        self.assertEqual(self._describe(self.remediation, self._figure(image)), SECOND)

    def test_describe_does_not_save_an_answer_about_a_whole_page(self) -> None:
        self._describe(self.remediation, self._figure(is_page_render=True))

        self.assertFalse(CachedAltText.objects.exists())

    def test_describe_does_not_save_a_missing_answer(self) -> None:
        self.client.describe.side_effect = NoDescriptionError("no text")

        with self.assertRaises(NoDescriptionError):
            self._describe(self.remediation)

        self.assertFalse(CachedAltText.objects.exists())

    def test_describe_uses_what_another_worker_saved_while_it_was_asking(self) -> None:
        def another_worker_saves_first(image_bytes, **kwargs) -> AltText:
            CachedAltText.objects.create(
                service_account=self.remediation.service_account,
                image_hash=hashlib.sha256(image_bytes).hexdigest(),
                client_version="model-a",
                alt_text="theirs",
                is_decorative=False,
            )
            return AltText("ours")

        self.client.describe.side_effect = another_worker_saves_first

        self.assertEqual(self._describe(self.remediation), AltText("theirs"))

    @parameterized.expand([("looking_up", "filter"), ("saving", "get_or_create")])
    @patch("common.db.drop_connection_if_safe", autospec=True, spec_set=True, return_value=True)
    def test_describe_survives_a_lost_connection_while(self, _name, method, _drop) -> None:
        real = getattr(CachedAltText.objects, method)
        failures = [OperationalError("connection is closed")]

        def fail_once(*args, **kwargs):
            if failures:
                raise failures.pop()
            return real(*args, **kwargs)

        with patch.object(CachedAltText.objects, method, side_effect=fail_once):
            answer = self._describe(self.remediation)

        self.assertEqual(answer, FIRST)
        # Only the database call is repeated: the image is not paid for twice.
        self.assertEqual(self.client.describe.call_count, 1)
        self.assertEqual(CachedAltText.objects.count(), 1)

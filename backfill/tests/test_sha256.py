from django.test import SimpleTestCase
from parameterized import parameterized
from rest_framework.serializers import ValidationError

from backfill.serializers.sha256 import lowercase_sha256

GOOD = "aB" * 32


class LowercaseSha256Tests(SimpleTestCase):
    def test_a_sha256_comes_back_in_lowercase(self) -> None:
        self.assertEqual(lowercase_sha256(GOOD), GOOD.lower())

    @parameterized.expand(
        [("empty", ""), ("short", "abc"), ("long", "a" * 65), ("not_hex", "g" * 64)]
    )
    def test_anything_else_is_refused(self, _name: str, value: str) -> None:
        with self.assertRaisesMessage(ValidationError, "hexadecimal"):
            lowercase_sha256(value)

    def test_empty_is_allowed_only_when_asked(self) -> None:
        self.assertEqual(lowercase_sha256("", allow_empty=True), "")
        with self.assertRaisesMessage(ValidationError, "or empty"):
            lowercase_sha256("abc", allow_empty=True)

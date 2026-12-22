from typing import BinaryIO

from django.test import SimpleTestCase
from parameterized import parameterized

from backfill.adapters.base import FileReaderAdapter, FileReadError


class FileReaderAdapterTests(SimpleTestCase):
    def test_a_subclass_cannot_skip_the_key_check(self) -> None:
        class Careless(FileReaderAdapter):
            name = "careless"  # type: ignore[assignment]

            def _open(self, key: str) -> BinaryIO:
                raise AssertionError("reached the source with an unsafe key")

        with self.assertRaises(FileReadError):
            Careless().open("../../etc/passwd")


class FilenameForKeyTests(SimpleTestCase):
    @parameterized.expand(
        [
            ("bare", "one.pdf", "one.pdf"),
            ("in_a_folder", "uploads/2024/one.pdf", "one.pdf"),
            ("with_spaces", "uploads/My File.pdf", "My File.pdf"),
        ]
    )
    def test_is_the_last_part_of_the_key(self, _name: str, key: str, expected: str) -> None:
        self.assertEqual(FileReaderAdapter.filename_for_key(key), expected)

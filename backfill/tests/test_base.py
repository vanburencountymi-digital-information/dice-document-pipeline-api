from typing import BinaryIO

from django.test import SimpleTestCase

from backfill.adapters.base import FileReaderAdapter, FileReadError


class FileReaderAdapterTests(SimpleTestCase):
    def test_a_subclass_cannot_skip_the_key_check(self) -> None:
        class Careless(FileReaderAdapter):
            name = "careless"  # type: ignore[assignment]

            def _open(self, key: str) -> BinaryIO:
                raise AssertionError("reached the source with an unsafe key")

        with self.assertRaises(FileReadError):
            Careless().open("../../etc/passwd")

import os
import tempfile
from pathlib import Path

from django.test import SimpleTestCase
from parameterized import parameterized

from backfill.adapters.base import AdapterError, FileReadError
from backfill.adapters.local_folder import FolderAdapter
from backfill.tests.helpers import HOSTILE_KEYS


class FolderAdapterTests(SimpleTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "root"
        (self.root / "sub").mkdir(parents=True)
        (self.root / "a.pdf").write_bytes(b"%PDF-a")
        (self.root / "sub" / "b.pdf").write_bytes(b"%PDF-b")
        # A file next to the root that no key may reach.
        (base / "secret.pdf").write_bytes(b"%PDF-secret")
        (base / "root-sibling").mkdir()
        (base / "root-sibling" / "x.pdf").write_bytes(b"%PDF-x")
        self.base = base
        self.adapter = FolderAdapter(self.root)

    @parameterized.expand([("top_level", "a.pdf", b"%PDF-a"), ("nested", "sub/b.pdf", b"%PDF-b")])
    def test_opens_files_inside_the_root(self, _name: str, key: str, expected: bytes) -> None:
        with self.adapter.open(key) as handle:
            self.assertEqual(handle.read(), expected)

    @parameterized.expand(HOSTILE_KEYS)
    def test_refuses_keys_that_leave_the_root(self, _name: str, key: str) -> None:
        with self.assertRaises(FileReadError):
            self.adapter.open(key)

    def test_refuses_a_sibling_folder_sharing_the_roots_name_prefix(self) -> None:
        # A string-prefix check would let "root-sibling" through; is_relative_to does not.
        with self.assertRaises(FileReadError):
            self.adapter.open("../root-sibling/x.pdf")

    def test_refuses_an_absolute_path_to_a_real_file_outside_the_root(self) -> None:
        with self.assertRaises(FileReadError):
            self.adapter.open(str(self.base / "secret.pdf"))

    def test_refuses_a_symlink_that_points_outside_the_root(self) -> None:
        os.symlink(self.base / "secret.pdf", self.root / "link.pdf")
        with self.assertRaises(FileReadError):
            self.adapter.open("link.pdf")

    @parameterized.expand([("missing_file", "nope.pdf"), ("a_directory", "sub")])
    def test_missing_or_non_file_raises_a_short_reason(self, _name: str, key: str) -> None:
        with self.assertRaises(FileReadError) as caught:
            self.adapter.open(key)
        self.assertNotIn(str(self.root), str(caught.exception))

    def test_error_is_an_adapter_error(self) -> None:
        self.assertTrue(issubclass(FileReadError, AdapterError))

    def test_name(self) -> None:
        self.assertEqual(self.adapter.name, "Folder Adapter")

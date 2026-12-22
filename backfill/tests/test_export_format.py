from django.test import SimpleTestCase
from parameterized import parameterized

from backfill.export_format import PARTIAL_SUFFIX, BundleMember, FileRole


class BundleMemberTests(SimpleTestCase):
    def test_the_names_a_reader_looks_for(self) -> None:
        self.assertEqual(BundleMember.MANIFEST, "manifest.json")
        self.assertEqual(BundleMember.FILES_DIR, "files")
        self.assertEqual(PARTIAL_SUFFIX, ".partial")


class FileRoleTests(SimpleTestCase):
    @parameterized.expand(
        [("original", FileRole.ORIGINAL, "original.pdf"), ("final", FileRole.FINAL, "final.pdf")]
    )
    def test_each_role_has_its_pdf_name(self, _name: str, role: FileRole, filename: str) -> None:
        self.assertEqual(role.filename, filename)

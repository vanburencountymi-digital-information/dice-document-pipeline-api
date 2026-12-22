from django.test import SimpleTestCase
from parameterized import parameterized

from backfill.bundle.layout import PARTIAL_SUFFIX, BundleMember, FileRole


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


class FileRoleMemberPathTests(SimpleTestCase):
    @parameterized.expand(
        [
            ("original", FileRole.ORIGINAL, "files/5a1c/original.pdf"),
            ("final", FileRole.FINAL, "files/5a1c/final.pdf"),
        ]
    )
    def test_each_pdf_has_a_fixed_place_under_its_remediation(
        self, _name: str, role: FileRole, expected: str
    ) -> None:
        self.assertEqual(role.member_path("5a1c"), expected)

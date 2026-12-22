from django.test import SimpleTestCase

from backfill.package_versions import OCR_PACKAGE_NAME, installed_version


class InstalledVersionTests(SimpleTestCase):
    def test_an_installed_package_gives_its_version(self) -> None:
        self.assertRegex(installed_version("django"), r"^\d+\.\d+")

    def test_a_package_that_is_not_installed_gives_an_empty_string(self) -> None:
        self.assertEqual(installed_version("no-such-package-anywhere"), "")

    def test_the_ocr_package_is_the_one_the_app_installs(self) -> None:
        self.assertEqual(OCR_PACKAGE_NAME, "opendataloader-pdf")
        self.assertNotEqual(installed_version(OCR_PACKAGE_NAME), "")

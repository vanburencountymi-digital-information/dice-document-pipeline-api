from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from backfill.lock import BackfillLocked, BackfillLockLost
from backfill.package_versions import OCR_PACKAGE_NAME
from backfill.services.export_service import ExportError, ExportResult, ExportService

COMMAND_MODULE = "backfill.management.commands.export_backfilled_remediations_to_zip"
OUTPUT = Path("/tmp/does-not-matter/bundle.zip")


def run_command(*args: str) -> str:
    out = StringIO()
    call_command("export_backfilled_remediations_to_zip", *args, stdout=out)
    return out.getvalue()


@patch(f"{COMMAND_MODULE}.ExportService", autospec=True)
class ExportBackfilledRemediationsCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.account = ServiceAccountFactory()

    def arguments(self) -> list[str]:
        return ["--service-account", str(self.account.id), "--output", str(OUTPUT)]

    def service(self, service_class) -> ExportService:
        return service_class.return_value

    def test_it_exports_the_chosen_account_to_the_chosen_file(self, service_class) -> None:
        self.service(service_class).export.return_value = ExportResult(OUTPUT, 3, [])

        run_command(*self.arguments())

        self.service(service_class).export.assert_called_once_with(self.account, OUTPUT)

    def test_it_says_how_many_documents_were_exported_and_where(self, service_class) -> None:
        self.service(service_class).export.return_value = ExportResult(OUTPUT, 3, [])

        output = run_command(*self.arguments())

        self.assertIn("3 documents", output)
        self.assertIn(str(OUTPUT), output)

    def test_it_lists_the_unfinished_documents_it_left_out(self, service_class) -> None:
        self.service(service_class).export.return_value = ExportResult(
            OUTPUT, 1, [("c" * 64, "queued"), ("d" * 64, "running")]
        )

        output = run_command(*self.arguments())

        self.assertIn("2 documents were not finished", output)
        self.assertIn(f"{'c' * 64} (queued)", output)
        self.assertIn(f"{'d' * 64} (running)", output)

    def test_an_unknown_account_is_refused_before_anything_is_written(self, service_class) -> None:
        with self.assertRaisesMessage(CommandError, "No service account with id 999999"):
            run_command("--service-account", "999999", "--output", str(OUTPUT))

        self.service(service_class).export.assert_not_called()

    @parameterized.expand(
        [
            ("refused_export", ExportError("Two versions."), 1),
            ("lock_held", BackfillLocked("Another run is going."), 2),
            ("lock_lost", BackfillLockLost("The lock was lost."), 2),
        ]
    )
    def test_a_refusal_is_a_plain_message_with_its_exit_code(
        self, service_class, _name: str, error: Exception, exit_code: int
    ) -> None:
        self.service(service_class).export.side_effect = error

        with self.assertRaises(CommandError) as raised:
            run_command(*self.arguments())

        self.assertEqual(str(raised.exception), str(error))
        self.assertEqual(raised.exception.returncode, exit_code)

    def test_the_service_gets_the_installed_ocr_package_version(self, service_class) -> None:
        self.service(service_class).export.return_value = ExportResult(OUTPUT, 1, [])
        with patch(f"{COMMAND_MODULE}.installed_version", return_value="9.9.9") as lookup:
            run_command(*self.arguments())

        lookup.assert_called_once_with(OCR_PACKAGE_NAME)
        service_class.assert_called_once_with(ocr_package_version="9.9.9")

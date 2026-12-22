import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from backfill.bundle.validator import BundleError
from backfill.import_errors import ImportConflict, ImportRefused
from backfill.lock import BackfillLocked, BackfillLockLost
from backfill.services.import_bundle_service import ImportBundleService
from backfill.services.types import ImportReport, SkippedDocument, SkipReason
from backfill.tests.helpers import BundleBuilder, use_temporary_storage
from remediation.models import Remediation, RemediationSource

COMMAND_MODULE = "backfill.management.commands.import_backfilled_remediations_from_zip"
SKIPPED = SkippedDocument("c" * 64, uuid4(), SkipReason.HAS_RESULT)


def run_command(*args: str) -> str:
    out = StringIO()
    call_command("import_backfilled_remediations_from_zip", *args, stdout=out)
    return out.getvalue()


@patch(f"{COMMAND_MODULE}.ImportBundleService", autospec=True)
class ImportBackfilledRemediationsCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.account = ServiceAccountFactory()

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bundle = Path(folder.name) / "bundle.zip"
        self.bundle.write_bytes(b"not read: the service is mocked")

    def arguments(self, *extra: str) -> list[str]:
        return ["--service-account", str(self.account.id), "--bundle", str(self.bundle), *extra]

    def service(self, service_class) -> ImportBundleService:
        return service_class.return_value

    def test_it_imports_the_bundle_into_the_chosen_account(self, service_class) -> None:
        self.service(service_class).import_bundle.return_value = ImportReport(3, [], 0)

        run_command(*self.arguments())

        (opened, account), options = self.service(service_class).import_bundle.call_args
        self.assertEqual(opened.name, str(self.bundle))
        self.assertEqual(account, self.account)
        self.assertEqual(options, {"replan_if_changed": False})

    def test_the_replan_flag_is_passed_on(self, service_class) -> None:
        self.service(service_class).import_bundle.return_value = ImportReport(1, [], 1)

        run_command(*self.arguments("--replan-if-changed"))

        options = self.service(service_class).import_bundle.call_args.kwargs
        self.assertEqual(options, {"replan_if_changed": True})

    def test_it_says_how_many_were_imported(self, service_class) -> None:
        self.service(service_class).import_bundle.return_value = ImportReport(3, [], 0)

        self.assertIn("Imported 3 documents", run_command(*self.arguments()))

    def test_it_lists_the_documents_it_left_alone_and_why(self, service_class) -> None:
        self.service(service_class).import_bundle.return_value = ImportReport(1, [SKIPPED], 0)

        output = run_command(*self.arguments())

        self.assertIn("Left alone: 1 document", output)
        self.assertIn(f"{'c' * 64}: it already has a finished result", output)

    def test_everything_skipped_is_success(self, service_class) -> None:
        self.service(service_class).import_bundle.return_value = ImportReport(0, [SKIPPED], 0)

        output = run_command(*self.arguments())

        self.assertIn("Imported 0 documents", output)

    def test_it_says_when_it_planned_again(self, service_class) -> None:
        self.service(service_class).import_bundle.return_value = ImportReport(2, [], 2)

        self.assertIn("Planned again after documents changed: 2", run_command(*self.arguments()))

    def test_an_unknown_account_is_refused_before_anything_is_read(self, service_class) -> None:
        with self.assertRaisesMessage(CommandError, "No service account with id 999999"):
            run_command("--service-account", "999999", "--bundle", str(self.bundle))

        self.service(service_class).import_bundle.assert_not_called()

    def test_a_missing_bundle_file_is_refused_with_exit_code_1(self, service_class) -> None:
        with self.assertRaises(CommandError) as raised:
            run_command("--service-account", str(self.account.id), "--bundle", "/no/such.zip")

        self.assertIn("Cannot read", str(raised.exception))
        self.assertEqual(raised.exception.returncode, 1)
        self.service(service_class).import_bundle.assert_not_called()

    def test_a_disk_error_during_the_import_is_not_called_a_bundle_read_error(
        self, service_class
    ) -> None:
        self.service(service_class).import_bundle.side_effect = OSError(28, "No space left")

        with self.assertRaises(OSError):
            run_command(*self.arguments())

    @parameterized.expand(
        [
            ("bad_bundle", BundleError("The export zip has no manifest.json."), 1),
            ("refused", ImportRefused("An id is used elsewhere."), 1),
            ("conflict", ImportConflict("A document changed."), 1),
            ("lock_held", BackfillLocked("Another run is going."), 2),
            ("lock_lost", BackfillLockLost("The lock was lost."), 2),
        ]
    )
    def test_a_stop_is_a_plain_message_with_its_exit_code(
        self, service_class, _name: str, error: Exception, exit_code: int
    ) -> None:
        self.service(service_class).import_bundle.side_effect = error

        with self.assertRaises(CommandError) as raised:
            run_command(*self.arguments())

        self.assertEqual(str(raised.exception), str(error))
        self.assertEqual(raised.exception.returncode, exit_code)


class ImportBackfilledRemediationsEndToEndTests(TestCase):
    """The command with the real service: a real zip in, rows and files out."""

    def setUp(self) -> None:
        use_temporary_storage(self)
        self.account = ServiceAccountFactory()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bundle = Path(folder.name) / "bundle.zip"

    def test_it_loads_a_bundle_and_a_second_run_leaves_everything_alone(self) -> None:
        builder = BundleBuilder(self.account, pipeline=settings.PIPELINE_VERSION)
        entry = builder.add_document()
        self.bundle.write_bytes(builder.build().getvalue())
        arguments = ["--service-account", str(self.account.id), "--bundle", str(self.bundle)]

        first = run_command(*arguments)
        second = run_command(*arguments)

        self.assertIn("Imported 1 document.", first)
        self.assertEqual(Remediation.objects.get().source, RemediationSource.BULK_IMPORT)
        self.assertEqual(str(Remediation.objects.get().id), entry["id"])
        self.assertIn("Imported 0 documents.", second)
        self.assertIn("Left alone: 1 document", second)
        self.assertEqual(Remediation.objects.count(), 1)

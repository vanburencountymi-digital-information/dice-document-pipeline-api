from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import ANY, patch
from zoneinfo import ZoneInfo

from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from backfill.lock import BackfillLocked, BackfillLockLost
from backfill.manifest.types import ManifestError
from backfill.services.backfill_service import (
    BackfillSummary,
    LoadResult,
    PreviewResult,
    RunResult,
    StopReason,
    WorkerBusy,
)
from backfill.tests.factories import BackfillRowFactory
from remediation.hybrid_client import HybridServerNotReady

COMMAND_MODULE = "backfill.management.commands.remediate_manifest_pdfs_local"
MANIFEST_SHA = "a" * 64


def patch_boundaries(test):
    """Mocks the command's collaborators; the test receives them as
    (self, mock_service_cls, mock_folder_cls, mock_s3_cls, mock_ocr_client_cls)."""
    # Innermost patch = first mock argument, so apply them in argument order.
    test = patch(f"{COMMAND_MODULE}.BackfillService", autospec=True)(test)
    test = patch(f"{COMMAND_MODULE}.FolderAdapter", autospec=True)(test)
    test = patch(f"{COMMAND_MODULE}.S3Adapter", autospec=True)(test)
    return patch(f"{COMMAND_MODULE}.wait_for_ocr", autospec=True)(test)


def configure_service(mock_service_cls, **overrides) -> None:
    """Gives the mocked service a quiet, successful run unless a test says otherwise."""
    service = mock_service_cls.return_value
    service.load_manifest.return_value = LoadResult(MANIFEST_SHA, 10, False)
    service.summary.return_value = BackfillSummary(
        left=5, done=5, failed=0, noncompliant=0, errored=0
    )
    service.run.return_value = RunResult(5, 5, 0, StopReason.LIMIT)
    service.failed_rows.return_value = []
    service.preview.return_value = PreviewResult(
        MANIFEST_SHA, 10, False, [(1, "a.pdf"), (2, "b.pdf")]
    )
    for name, value in overrides.items():
        getattr(service, name).configure_mock(**value)


@override_settings(
    BACKFILL_TIME_ZONE="UTC",
    RUN_OCR=False,
    OPENDATALOADER_HYBRID_URL="http://localhost:5002",
    OCR_READY_TIMEOUT_SECONDS=600,
    OCR_READY_POLL_SECONDS=5,
    PIPELINE_VERSION="9.9.9",
)
class LocalBackfillCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.account = ServiceAccountFactory()

    def setUp(self) -> None:
        self.stdout = StringIO()

    def run_command(self, *extra: str, source: tuple[str, ...] = ("--folder", "/pdfs")) -> str:
        call_command(
            "remediate_manifest_pdfs_local",
            "--manifest",
            "/manifests/m.csv",
            "--service-account",
            str(self.account.pk),
            *source,
            *extra,
            stdout=self.stdout,
        )
        return self.stdout.getvalue()

    @patch_boundaries
    def test_reads_from_the_folder_given(self, service_cls, folder_cls, s3_cls, _ocr) -> None:
        configure_service(service_cls)

        self.run_command()

        folder_cls.assert_called_once_with(Path("/pdfs"))
        s3_cls.assert_not_called()
        service_cls.assert_called_once_with(folder_cls.return_value)

    @patch_boundaries
    def test_reads_from_s3_with_the_s3_flag(self, service_cls, folder_cls, s3_cls, _ocr) -> None:
        configure_service(service_cls)

        self.run_command(source=("--s3",))

        s3_cls.assert_called_once_with()
        folder_cls.assert_not_called()
        service_cls.assert_called_once_with(s3_cls.return_value)

    @patch_boundaries
    def test_s3_that_is_not_configured_is_a_plain_error(
        self, service_cls, _folder, s3_cls, _ocr
    ) -> None:
        s3_cls.side_effect = ImproperlyConfigured("Set BACKFILL_S3_BUCKET_NAME to read from S3.")

        with self.assertRaisesMessage(CommandError, "BACKFILL_S3_BUCKET_NAME"):
            self.run_command(source=("--s3",))

        service_cls.return_value.load_manifest.assert_not_called()

    @patch_boundaries
    def test_an_unknown_service_account_is_refused_before_anything_is_loaded(
        self, service_cls, _folder, _s3, _ocr
    ) -> None:
        with self.assertRaisesMessage(CommandError, "service account"):
            call_command(
                "remediate_manifest_pdfs_local",
                "--manifest", "/m.csv",
                "--service-account", "999999",
                "--folder", "/pdfs",
            )  # fmt: skip

        service_cls.return_value.load_manifest.assert_not_called()

    @patch_boundaries
    def test_loads_the_manifest_then_runs_what_it_loaded(self, service_cls, *_boundaries) -> None:
        configure_service(service_cls)

        self.run_command("--limit", "5", "--retry-failed")

        service = service_cls.return_value
        service.load_manifest.assert_called_once_with(Path("/manifests/m.csv"), self.account)
        service.run.assert_called_once_with(
            MANIFEST_SHA,
            limit=5,
            stop_at=None,
            include_failed=True,
            before_first_file=ANY,
        )

    @patch_boundaries
    def test_without_flags_it_runs_everything_and_does_not_retry_failures(
        self, service_cls, *_boundaries
    ) -> None:
        configure_service(service_cls)

        self.run_command()

        service_cls.return_value.run.assert_called_once_with(
            MANIFEST_SHA,
            limit=None,
            stop_at=None,
            include_failed=False,
            before_first_file=ANY,
        )

    @parameterized.expand(
        [
            ("later_today", "2026-12-21 19:00", "America/Detroit", "2026-12-22 06:30"),
            ("earlier_time_means_tomorrow", "2026-12-21 05:00", "UTC", "2026-12-21 06:30"),
            ("same_minute_means_tomorrow", "2026-12-21 06:30", "UTC", "2026-12-22 06:30"),
            ("start_after_midnight", "2026-12-21 23:50", "UTC", "2026-12-22 06:30"),
        ]
    )
    @patch_boundaries
    def test_stop_at_is_the_next_time_the_clock_shows_that_in_the_zone(
        self, _name: str, now_local: str, zone: str, expected: str, service_cls, *_boundaries
    ) -> None:
        configure_service(service_cls)
        tz = ZoneInfo(zone)
        now = datetime.strptime(now_local, "%Y-%m-%d %H:%M").replace(tzinfo=tz)

        with (
            override_settings(BACKFILL_TIME_ZONE=zone),
            patch(f"{COMMAND_MODULE}.timezone.now", return_value=now),
        ):
            self.run_command("--stop-at", "06:30")

        self.assertEqual(
            service_cls.return_value.run.call_args.kwargs["stop_at"],
            datetime.strptime(expected, "%Y-%m-%d %H:%M").replace(tzinfo=tz),
        )

    @parameterized.expand(
        [
            ("detroit", "America/Detroit", datetime(2026, 12, 22, 11, 30, tzinfo=UTC)),
            ("utc", "UTC", datetime(2026, 12, 22, 6, 30, tzinfo=UTC)),
        ]
    )
    @patch_boundaries
    def test_the_zone_setting_decides_what_the_clock_says(
        self, _name: str, zone: str, expected: datetime, service_cls, *_boundaries
    ) -> None:
        configure_service(service_cls)
        now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)  # 07:00 in Detroit, 12:00 in UTC

        with (
            override_settings(BACKFILL_TIME_ZONE=zone),
            patch(f"{COMMAND_MODULE}.timezone.now", return_value=now),
        ):
            self.run_command("--stop-at", "06:30")

        self.assertEqual(service_cls.return_value.run.call_args.kwargs["stop_at"], expected)

    @parameterized.expand([("hours", "25:00"), ("minutes", "10:75")])
    @patch_boundaries
    def test_a_stop_time_that_is_not_hh_mm_is_refused(
        self, _name: str, text: str, *_boundaries
    ) -> None:
        with self.assertRaisesMessage(CommandError, "--stop-at must be a time like 06:30"):
            self.run_command("--stop-at", text)

    @patch_boundaries
    def test_stop_at_is_passed_as_the_next_such_time_and_printed_with_its_zone(
        self, service_cls, *_boundaries
    ) -> None:
        configure_service(service_cls)

        with patch(
            f"{COMMAND_MODULE}.timezone.now", return_value=datetime(2026, 12, 21, 19, 0, tzinfo=UTC)
        ):
            output = self.run_command("--stop-at", "06:30")

        stop_at = service_cls.return_value.run.call_args.kwargs["stop_at"]
        self.assertEqual(stop_at, datetime(2026, 12, 22, 6, 30, tzinfo=UTC))
        self.assertIn("2026-12-22 06:30", output)
        self.assertIn("UTC", output)

    @parameterized.expand([("zero", "0"), ("negative", "-3"), ("words", "many")])
    @patch_boundaries
    def test_a_limit_that_is_not_a_positive_number_is_refused(
        self, _name, value, service_cls, *_boundaries
    ) -> None:
        with self.assertRaisesMessage(CommandError, "--limit"):
            self.run_command("--limit", value)

        service_cls.return_value.load_manifest.assert_not_called()

    @patch_boundaries
    def test_a_bad_stop_time_is_refused_before_anything_is_loaded(
        self, service_cls, *_boundaries
    ) -> None:
        with self.assertRaisesMessage(CommandError, "HH:MM"):
            self.run_command("--stop-at", "tomorrow")

        service_cls.return_value.load_manifest.assert_not_called()

    @override_settings(BACKFILL_TIME_ZONE="Not/AZone")
    @patch_boundaries
    def test_an_unknown_time_zone_is_a_plain_error(self, service_cls, *_boundaries) -> None:
        with self.assertRaisesMessage(CommandError, "BACKFILL_TIME_ZONE"):
            self.run_command("--stop-at", "06:30")

        service_cls.return_value.load_manifest.assert_not_called()

    @patch_boundaries
    def test_the_summary_says_in_plain_english_what_happened(
        self, service_cls, *_boundaries
    ) -> None:
        configure_service(
            service_cls,
            summary={
                "return_value": BackfillSummary(
                    left=4, done=20, failed=2, noncompliant=3, errored=1
                )
            },
            run={"return_value": RunResult(5, 5, 0, StopReason.LIMIT)},
        )

        output = self.run_command()

        for phrase in (
            "5 files processed",
            "20 done",
            "2 failed",
            "4 left",
            "3 of the done files did not meet the accessibility standard",
            "1 of the done files ended in an error",
            "reached the limit",
            "9.9.9",
        ):
            self.assertIn(phrase, output)

    @parameterized.expand(
        [
            (StopReason.LIMIT, "reached the limit"),
            (StopReason.STOP_AT, "stop time passed"),
            (StopReason.NOTHING_LEFT, "no files left"),
        ]
    )
    @patch_boundaries
    def test_it_says_why_the_run_stopped(self, reason, phrase, service_cls, *_boundaries) -> None:
        configure_service(service_cls, run={"return_value": RunResult(1, 1, 0, reason)})

        self.assertIn(phrase, self.run_command())

    @patch_boundaries
    def test_a_long_list_of_failures_is_cut_short_and_says_how_many_more(
        self, service_cls, *_boundaries
    ) -> None:
        configure_service(service_cls)
        service_cls.return_value.failed_rows.return_value = [
            BackfillRowFactory.build(sequence=n, file_source_key=f"f{n}.pdf", error="x")
            for n in range(1, 26)
        ]

        output = self.run_command()

        self.assertIn("20: f20.pdf", output)
        self.assertNotIn("21: f21.pdf", output)
        self.assertIn("and 5 more", output)

    @parameterized.expand(
        [(1, "1 file processed"), (2, "2 files processed"), (0, "0 files processed")]
    )
    @patch_boundaries
    def test_counts_use_the_singular_for_one_file(
        self, count, phrase, service_cls, *_boundaries
    ) -> None:
        configure_service(
            service_cls, run={"return_value": RunResult(count, count, 0, StopReason.LIMIT)}
        )

        self.assertIn(phrase, self.run_command())

    @patch_boundaries
    def test_it_says_when_the_manifest_was_already_loaded(self, service_cls, *_boundaries) -> None:
        configure_service(
            service_cls, load_manifest={"return_value": LoadResult(MANIFEST_SHA, 10, True)}
        )

        self.assertIn("already loaded", self.run_command())

    @patch_boundaries
    def test_a_clean_run_exits_normally(self, service_cls, *_boundaries) -> None:
        configure_service(service_cls)

        self.run_command()  # raises nothing: exit code 0

    @patch_boundaries
    def test_any_failed_file_makes_the_exit_code_1_after_the_summary_is_printed(
        self, service_cls, *_boundaries
    ) -> None:
        configure_service(service_cls, run={"return_value": RunResult(5, 4, 1, StopReason.LIMIT)})
        service_cls.return_value.failed_rows.return_value = [
            BackfillRowFactory.build(
                sequence=7, file_source_key="docs/bad.pdf", error="Object not found."
            )
        ]

        with self.assertRaises(CommandError) as raised:
            self.run_command()

        self.assertEqual(raised.exception.returncode, 1)
        self.assertIn("1 failed", self.stdout.getvalue())
        self.assertIn("7: docs/bad.pdf: Object not found", self.stdout.getvalue())
        self.assertIn("--retry-failed", str(raised.exception))

    @parameterized.expand(
        [
            (
                "locked",
                BackfillLocked("Another remediate_manifest_pdfs_local run is already going."),
            ),
            ("worker_busy", WorkerBusy()),
            ("lock_lost", BackfillLockLost()),
        ]
    )
    @patch_boundaries
    def test_another_run_or_a_busy_worker_is_exit_code_2(
        self, _name, error, service_cls, *_b
    ) -> None:
        configure_service(service_cls)
        service_cls.return_value.run.side_effect = error

        with self.assertRaises(CommandError) as raised:
            self.run_command()

        self.assertEqual(raised.exception.returncode, 2)

    @patch_boundaries
    def test_a_bad_manifest_is_exit_code_1_with_its_own_message(self, service_cls, *_b) -> None:
        service_cls.return_value.load_manifest.side_effect = ManifestError("Row 3: bad sequence.")

        with self.assertRaises(CommandError) as raised:
            self.run_command()

        self.assertEqual(raised.exception.returncode, 1)
        self.assertIn("Row 3", str(raised.exception))
        service_cls.return_value.run.assert_not_called()

    def run_and_get_the_before_first_file_function(self, service_cls):
        """Runs the command against the mocked service and returns what it passed as
        `before_first_file`, so a test can call it as the real service would."""
        configure_service(service_cls)
        self.run_command()
        return service_cls.return_value.run.call_args.kwargs["before_first_file"]

    @patch_boundaries
    def test_the_ocr_wait_is_handed_to_the_service_not_done_before_the_run(
        self, service_cls, _folder, _s3, wait_for_ocr
    ) -> None:
        with override_settings(RUN_OCR=True):
            self.run_and_get_the_before_first_file_function(service_cls)

        wait_for_ocr.assert_not_called()

    @patch_boundaries
    def test_when_the_service_calls_it_the_wait_runs_when_ocr_is_on(
        self, service_cls, _folder, _s3, wait_for_ocr
    ) -> None:
        wait = self.run_and_get_the_before_first_file_function(service_cls)

        with override_settings(RUN_OCR=True):
            wait()

        wait_for_ocr.assert_called_once_with()

    @parameterized.expand(
        [
            ("ocr_off", {"RUN_OCR": False}),
            ("no_server_url", {"RUN_OCR": True, "OPENDATALOADER_HYBRID_URL": ""}),
        ]
    )
    @patch_boundaries
    def test_the_wait_does_nothing_without_ocr(
        self, _name, settings_override, service_cls, _folder, _s3, wait_for_ocr
    ) -> None:
        wait = self.run_and_get_the_before_first_file_function(service_cls)

        with override_settings(**settings_override):
            wait()

        wait_for_ocr.assert_not_called()

    @patch_boundaries
    def test_an_ocr_server_that_never_comes_up_is_exit_code_1(
        self, service_cls, _folder, _s3, wait_for_ocr
    ) -> None:
        wait = self.run_and_get_the_before_first_file_function(service_cls)
        wait_for_ocr.side_effect = HybridServerNotReady("OCR never started")

        with override_settings(RUN_OCR=True), self.assertRaises(CommandError) as raised:
            wait()

        self.assertEqual(raised.exception.returncode, 1)

    @patch_boundaries
    def test_dry_run_lists_the_files_and_changes_nothing(
        self, service_cls, _folder, _s3, wait_for_ocr
    ) -> None:
        configure_service(service_cls)

        with override_settings(RUN_OCR=True):
            output = self.run_command("--dry-run", "--limit", "2", "--retry-failed")

        service = service_cls.return_value
        service.preview.assert_called_once_with(
            Path("/manifests/m.csv"), limit=2, include_failed=True
        )
        service.load_manifest.assert_not_called()
        service.run.assert_not_called()
        wait_for_ocr.assert_not_called()
        for phrase in ("Dry run", "a.pdf", "b.pdf", "not loaded yet", "10 files"):
            self.assertIn(phrase, output)

    @patch_boundaries
    def test_dry_run_with_a_bad_manifest_is_exit_code_1(self, service_cls, *_b) -> None:
        service_cls.return_value.preview.side_effect = ManifestError("Row 1: empty key.")

        with self.assertRaises(CommandError) as raised:
            self.run_command("--dry-run")

        self.assertEqual(raised.exception.returncode, 1)

from uuid import UUID

from django.test import SimpleTestCase
from parameterized import parameterized

from remediation.build_storage_paths import (
    IMPORTED_STEP,
    build_original_path,
    build_step_output_dir,
)
from remediation.models import RemediationArtifact

REMEDIATION_ID = UUID("11111111-2222-3333-4444-555555555555")


class BuildStoragePathsTests(SimpleTestCase):
    def test_original_path_is_keyed_by_account_hash_and_filename(self) -> None:
        self.assertEqual(
            build_original_path(7, "abc123", "report.pdf"), "remediations/7/abc123/report.pdf"
        )

    @parameterized.expand(
        [
            ("precheck", RemediationArtifact.Step.PRECHECK, "precheck"),
            ("postcheck", RemediationArtifact.Step.POSTCHECK, "postcheck"),
            ("imported", IMPORTED_STEP, "imported"),
        ]
    )
    def test_step_output_dir_ends_in_the_step_and_a_slash(
        self, _name: str, step: str, expected_slot: str
    ) -> None:
        self.assertEqual(
            build_step_output_dir(7, "abc123", REMEDIATION_ID, step),
            f"remediations/7/abc123/{REMEDIATION_ID}/{expected_slot}/",
        )

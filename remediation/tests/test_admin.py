from __future__ import annotations

from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory, TestCase
from parameterized import parameterized

from remediation.admin import PipelineConfigAdmin, PipelineConfigForm, RemediationAdmin
from remediation.models import PipelineConfig, Remediation
from remediation.tests.factories import (
    PipelineConfigFactory,
    RemediationContentCheckFactory,
    RemediationFactory,
)


class PipelineConfigFormTests(TestCase):
    def test_choices_offer_only_the_none_option_when_no_remediations_exist(self) -> None:
        form = PipelineConfigForm()

        self.assertEqual(
            list(form.fields["retry_floor_version"].choices),
            [("", "(none — nothing auto-retries)")],
        )

    def test_choices_are_populated_from_distinct_pipeline_versions(self) -> None:
        RemediationFactory(pipeline_version="1.0.0")
        RemediationFactory(pipeline_version="1.1.0")
        RemediationFactory(pipeline_version="1.0.0")  # duplicate, shouldn't repeat

        form = PipelineConfigForm()

        self.assertEqual(
            list(form.fields["retry_floor_version"].choices),
            [
                ("", "(none — nothing auto-retries)"),
                ("1.0.0", "1.0.0"),
                ("1.1.0", "1.1.0"),
            ],
        )

    def test_choices_are_sorted_by_semver_not_string(self) -> None:
        RemediationFactory(pipeline_version="1.9.0")
        RemediationFactory(pipeline_version="1.10.0")
        RemediationFactory(pipeline_version="1.2.0")

        form = PipelineConfigForm()

        self.assertEqual(
            [value for value, _ in form.fields["retry_floor_version"].choices],
            ["", "1.2.0", "1.9.0", "1.10.0"],
        )

    def test_choices_exclude_blank_pipeline_versions(self) -> None:
        RemediationFactory(pipeline_version="")

        form = PipelineConfigForm()

        self.assertEqual(
            list(form.fields["retry_floor_version"].choices),
            [("", "(none — nothing auto-retries)")],
        )


class PipelineConfigAdminTests(TestCase):
    def setUp(self) -> None:
        self.admin = PipelineConfigAdmin(PipelineConfig, AdminSite())
        self.request = RequestFactory().get("/admin/")

    def test_add_permission_allowed_when_no_config_exists_yet(self) -> None:
        self.assertTrue(self.admin.has_add_permission(self.request))

    def test_add_permission_denied_once_a_config_row_exists(self) -> None:
        PipelineConfigFactory()

        self.assertFalse(self.admin.has_add_permission(self.request))


class RemediationAdminTests(TestCase):
    def test_add_permission_is_always_denied(self) -> None:
        admin = RemediationAdmin(Remediation, AdminSite())
        request = RequestFactory().get("/admin/")

        self.assertFalse(admin.has_add_permission(request))

    def test_source_cannot_be_edited(self) -> None:
        # `source` records where a row came from (ADR 0048), so staff must not relabel it.
        admin = RemediationAdmin(Remediation, AdminSite())

        self.assertIn("source", admin.readonly_fields)


class RemediationAdminReviewItemsTests(TestCase):
    def setUp(self) -> None:
        self.admin = RemediationAdmin(Remediation, AdminSite())

    def test_review_items_lists_each_item_on_its_own_line(self) -> None:
        check = RemediationContentCheckFactory(manual_review_items=["First <item>", "Second"])

        self.assertEqual(self.admin.review_items(check.remediation), "First &lt;item&gt;<br>Second")

    @parameterized.expand([("checked", True, "Nothing"), ("unchecked", False, "Not checked")])
    def test_review_items_says_when_there_are_none_because_it_was(
        self, _name, checked, expected
    ) -> None:
        remediation = RemediationFactory()
        if checked:
            RemediationContentCheckFactory(remediation=remediation)

        self.assertEqual(self.admin.review_items(remediation), expected)

    def test_review_items_is_shown_on_the_job_page(self) -> None:
        self.assertIn("review_items", self.admin.readonly_fields)

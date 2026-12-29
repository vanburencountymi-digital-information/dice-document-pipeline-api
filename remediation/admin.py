from typing import Any

from django import forms
from django.contrib import admin
from django.http import HttpRequest
from django.utils.html import format_html_join
from django.utils.safestring import SafeString, mark_safe
from packaging.version import InvalidVersion, Version

from remediation.models import CachedAltText, PipelineConfig, Remediation


def _version_sort_key(value: str) -> Version:
    try:
        return Version(value)
    except InvalidVersion:
        return Version("0.0.0")


class PipelineConfigForm(forms.ModelForm):
    class Meta:
        model = PipelineConfig
        fields = ["retry_floor_version"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        versions = sorted(
            {v for v in Remediation.objects.values_list("pipeline_version", flat=True) if v},
            key=_version_sort_key,
        )
        self.fields["retry_floor_version"] = forms.ChoiceField(
            choices=[("", "(none — nothing auto-retries)"), *[(v, v) for v in versions]],
            required=False,
        )


@admin.register(PipelineConfig)
class PipelineConfigAdmin(admin.ModelAdmin):
    form = PipelineConfigForm

    def has_add_permission(self, request: HttpRequest) -> bool:
        return not PipelineConfig.objects.exists()


@admin.register(CachedAltText)
class CachedAltTextAdmin(admin.ModelAdmin):
    """So wrong alt text can be found and deleted; the image is then asked about again."""

    list_display = ["__str__", "is_decorative", "service_account", "client_version", "created_at"]
    search_fields = ["alt_text", "image_hash"]
    readonly_fields = [
        "service_account",
        "image_hash",
        "client_version",
        "alt_text",
        "is_decorative",
    ]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False


@admin.register(Remediation)
class RemediationAdmin(admin.ModelAdmin):
    list_display = ["id", "service_account", "status", "pipeline_version", "created_at"]
    list_filter = ["status"]
    readonly_fields = [
        "id",
        "service_account",
        "status",
        "source_pdf_uri",
        "content_hash",
        "original_filename",
        "error",
        "pipeline_version",
        "source",
        "created_at",
        "started_at",
        "completed_at",
        "review_items",
    ]

    @admin.display(description="To review")
    def review_items(self, remediation: Remediation) -> str | SafeString:
        """Takes: a job. Returns: what the content check asks a person to look at."""
        check = getattr(remediation, "content_check", None)
        if check is None:
            return "Not checked"
        items = ((item,) for item in check.manual_review_items)
        return format_html_join(mark_safe("<br>"), "{}", items) or "Nothing"

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

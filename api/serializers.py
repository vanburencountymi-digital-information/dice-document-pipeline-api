from rest_framework import serializers

from common.throttle_scopes import LimitKind


class ForbiddenSerializer(serializers.Serializer):
    """Body of the 403 for an account whose limits are not fully set. An administrator has to
    fix the account."""

    detail = serializers.CharField()


# The `code` of the 404 for a dedupe_only submit that has no finished result. A client matches on
# this, not on the wording of `detail`. The WordPress plugin copies the value
# (Client::NO_FINISHED_RESULT_CODE), and each side has a test that pins it: here
# test_dedupe_only_miss_carries_a_code_a_client_can_match_on, in the plugin
# test_a_dedupe_only_404_is_not_imported_and_leaves_the_badge_and_log_alone. Change one, change both.
NO_FINISHED_RESULT_CODE = "no_finished_result"
NO_FINISHED_RESULT_DETAIL = "No finished result for this file."


class NotFoundSerializer(serializers.Serializer):
    """Body of a 404: there is nothing to return for this document."""

    detail = serializers.CharField()


class NoFinishedResultSerializer(NotFoundSerializer):
    """Body of the 404 for a dedupe_only submit with no finished result."""

    code = serializers.ChoiceField(
        choices=[NO_FINISHED_RESULT_CODE],
        help_text=f"Always `{NO_FINISHED_RESULT_CODE}`: the file is new to this account, or its "
        "latest run is not finished.",
    )

    @classmethod
    def body(cls) -> dict[str, str]:
        """The one body this 404 has. A plain dict, so it can be an exception's detail: DRF sends a
        dict detail as the whole response body, where it would drop the exception's `code`."""
        return dict(
            cls({"detail": NO_FINISHED_RESULT_DETAIL, "code": NO_FINISHED_RESULT_CODE}).data
        )


class IPThrottledSerializer(serializers.Serializer):
    """Body of the 429 for too many requests from one IP address, or too many wrong tokens.
    `Retry-After` says how many seconds to wait."""

    detail = serializers.CharField()


class SubmissionLimitSerializer(serializers.Serializer):
    """Body of the 429 for a used-up submission limit."""

    detail = serializers.CharField()
    limit = serializers.ChoiceField(
        choices=[kind.value for kind in LimitKind],
        help_text="Which limit was hit.",
    )
    retry_after = serializers.IntegerField(help_text="Seconds to wait before sending again.")
    remaining = serializers.IntegerField()
    resets_at = serializers.DateTimeField()

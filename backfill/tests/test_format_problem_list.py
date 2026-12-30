from django.test import SimpleTestCase
from rest_framework import serializers

from backfill.format_problem_list import MAX_REPORTED_PROBLEMS, cap_problems, describe_problems


class DescribeProblemsTests(SimpleTestCase):
    def describe(self, errors: object, limit: int = 10) -> str:
        return describe_problems(errors, "Not valid:", limit=limit)

    def test_each_problem_says_where_it_is(self) -> None:
        errors = {
            "versions": {"pipeline": ["Required."]},
            "remediations": [{}, {"status": ["Must be a finished status."]}],
        }

        self.assertEqual(
            self.describe(errors),
            "Not valid:\n"
            "  versions.pipeline: Required.\n"
            "  remediations[1].status: Must be a finished status.",
        )

    def test_a_bad_item_in_a_real_serializer_list_is_shown_by_its_position(self) -> None:
        class Item(serializers.Serializer):
            status = serializers.IntegerField()

        class Outer(serializers.Serializer):
            remediations = Item(many=True)

        serializer = Outer(data={"remediations": [{"status": 1}, {"status": "x"}]})
        serializer.is_valid()

        self.assertEqual(
            self.describe(serializer.errors),
            "Not valid:\n  remediations[1].status: A valid integer is required.",
        )

    def test_only_the_first_few_are_shown_and_the_rest_counted(self) -> None:
        errors = {"remediations": [{"status": ["Bad."]} for _ in range(5)]}

        message = self.describe(errors, limit=2)

        self.assertEqual(len(message.splitlines()), 4)
        self.assertTrue(message.endswith("  ...and 3 more problems."))

    def test_text_from_the_bundle_in_a_problem_is_printable(self) -> None:
        errors = {"remediations": [{"a\x1bkey": ['"x\x1b[0m" is not valid.']}]}

        self.assertNotIn("\x1b", self.describe(errors))


class CapProblemsTests(SimpleTestCase):
    def test_a_short_list_is_returned_as_it_is(self) -> None:
        self.assertEqual(cap_problems(["a", "b"], limit=2), ["a", "b"])

    def test_a_long_list_is_cut_and_the_rest_counted(self) -> None:
        self.assertEqual(
            cap_problems(["a", "b", "c", "d"], limit=2), ["a", "b", "...and 2 more problems."]
        )

    def test_the_input_list_is_left_alone(self) -> None:
        problems = ["a", "b", "c"]

        cap_problems(problems, limit=1)

        self.assertEqual(problems, ["a", "b", "c"])


class DefaultLimitTests(SimpleTestCase):
    def test_both_cut_at_the_shared_limit_unless_told_otherwise(self) -> None:
        problems = [str(number) for number in range(MAX_REPORTED_PROBLEMS + 3)]

        self.assertEqual(len(cap_problems(problems)), MAX_REPORTED_PROBLEMS + 1)
        self.assertIn("...and 3 more problems.", describe_problems({"x": problems}, "Not valid:"))

from django.test import SimpleTestCase
from parameterized import parameterized

from backfill.sanitize_text import MAX_SHOWN_TEXT, printable, printable_repr, quoted


class PrintableTests(SimpleTestCase):
    @parameterized.expand(
        [
            ("plain", "report.pdf", "report.pdf"),
            ("escape_sequence", "a\x1b[31mred", "a?[31mred"),
            ("newline", "a\nb", "a?b"),
            ("non_ascii", "caf\u00e9", "caf?"),
            ("right_to_left_override", "a\u202eb", "a?b"),
        ]
    )
    def test_anything_but_printable_ascii_becomes_a_question_mark(
        self, _name: str, text: str, expected: str
    ) -> None:
        self.assertEqual(printable(text), expected)

    def test_long_text_is_cut_short(self) -> None:
        self.assertEqual(len(printable("a" * 1000)), MAX_SHOWN_TEXT)

    def test_quoted_and_printable_repr_are_printable_too(self) -> None:
        self.assertEqual(quoted("a\x1bb"), "'a?b'")
        # `repr` already writes the escape character as the four printable characters \x1b.
        self.assertEqual(printable_repr("a\x1bb"), "'a\\x1bb'")
        self.assertEqual(printable_repr("a\u202eb"), "'a\\u202eb'")
        self.assertEqual(printable_repr(None), "None")

from django.test import SimpleTestCase
from parameterized import parameterized

from backfill.serializers import (
    MAX_FILENAME_LENGTH,
    SHA256_HEX,
    ManifestColumn,
    ManifestRowSerializer,
)
from remediation.models import SHA256_HEX_LENGTH, Remediation

GOOD_HASH = "a" * 64
GOOD_ROW = {
    "sequence": "1",
    "file_source_key": "a/one.pdf",
    "external_attachment_id": "77",
    "content_hash": GOOD_HASH,
}


def serializer_for(**changes: str) -> ManifestRowSerializer:
    serializer = ManifestRowSerializer(data={**GOOD_ROW, **changes})
    serializer.is_valid()
    return serializer


class ManifestRowSerializerTests(SimpleTestCase):
    def test_the_columns_are_the_fields_in_file_order(self) -> None:
        self.assertEqual(list(ManifestRowSerializer().fields), list(ManifestColumn))

    def test_a_good_row_is_valid_and_gives_typed_values(self) -> None:
        serializer = serializer_for()

        self.assertEqual(serializer.errors, {})
        self.assertEqual(
            dict(serializer.validated_data),
            {
                "sequence": 1,
                "file_source_key": "a/one.pdf",
                "external_attachment_id": "77",
                "content_hash": GOOD_HASH,
            },
        )

    def test_the_external_id_and_hash_may_be_empty(self) -> None:
        serializer = serializer_for(external_attachment_id="", content_hash="")

        self.assertEqual(serializer.errors, {})

    @parameterized.expand(
        [
            ("sequence_not_a_number", "sequence", "x", "integer"),
            ("sequence_zero", "sequence", "0", "greater than or equal to 1"),
            ("sequence_negative", "sequence", "-1", "greater than or equal to 1"),
            ("sequence_decimal", "sequence", "1.5", "integer"),
            ("sequence_too_big", "sequence", "2147483648", "less than or equal to"),
            ("sequence_empty", "sequence", "", "integer"),
            ("key_empty", "file_source_key", "", "blank"),
            ("key_not_pdf", "file_source_key", "one.txt", ".pdf"),
            ("key_parent_segment", "file_source_key", "../one.pdf", "relative path"),
            ("key_absolute", "file_source_key", "/etc/one.pdf", "relative path"),
            ("key_double_slash", "file_source_key", "a//one.pdf", "relative path"),
            ("key_backslash", "file_source_key", "a\\one.pdf", "relative path"),
            ("key_control_character", "file_source_key", "a\x07one.pdf", "relative path"),
            ("key_too_long", "file_source_key", f"{'a' * 497}.pdf", "500"),
            ("filename_too_long", "file_source_key", f"a/{'b' * 252}.pdf", "255"),
            ("external_id_too_long", "external_attachment_id", "9" * 65, "64"),
            ("content_hash_not_hex", "content_hash", "z" * 64, "hexadecimal"),
            ("content_hash_too_short", "content_hash", "abc123", "hexadecimal"),
        ]
    )
    def test_refuses_a_bad_value_and_names_the_field(
        self, _name: str, field: str, value: str, expected_word: str
    ) -> None:
        serializer = serializer_for(**{field: value})

        self.assertEqual(list(serializer.errors), [field])
        self.assertIn(expected_word, str(serializer.errors[field]))

    def test_the_key_is_kept_exactly_as_written(self) -> None:
        serializer = serializer_for(file_source_key=" a.pdf")

        self.assertEqual(serializer.validated_data["file_source_key"], " a.pdf")

    def test_the_other_cells_lose_stray_spaces(self) -> None:
        serializer = serializer_for(
            sequence=" 1 ", external_attachment_id=" 77 ", content_hash=f" {GOOD_HASH} "
        )

        self.assertEqual(serializer.errors, {})
        self.assertEqual(serializer.validated_data["sequence"], 1)
        self.assertEqual(serializer.validated_data["external_attachment_id"], "77")
        self.assertEqual(serializer.validated_data["content_hash"], GOOD_HASH)

    def test_the_hash_is_lowercased(self) -> None:
        serializer = serializer_for(content_hash="A" * 64)

        self.assertEqual(serializer.validated_data["content_hash"], "a" * 64)

    def test_a_whole_number_written_with_a_decimal_point_is_accepted(self) -> None:
        # DRF's integer field reads "1.0" as 1. Harmless, and not worth a rule of our own.
        serializer = serializer_for(sequence="1.0")

        self.assertEqual(serializer.validated_data["sequence"], 1)


class LimitsTests(SimpleTestCase):
    def test_the_file_name_limit_is_the_size_of_the_stored_file_name(self) -> None:
        field = Remediation._meta.get_field("original_filename")

        self.assertEqual(MAX_FILENAME_LENGTH, field.max_length)

    def test_the_hash_pattern_is_as_long_as_a_sha256(self) -> None:
        self.assertTrue(SHA256_HEX.fullmatch("a" * SHA256_HEX_LENGTH))
        self.assertFalse(SHA256_HEX.fullmatch("a" * (SHA256_HEX_LENGTH + 1)))

import hashlib
from dataclasses import fields

from django.test import SimpleTestCase
from parameterized import parameterized

from backfill.manifest.parse_manifest import parse_manifest
from backfill.manifest.types import ManifestError, ManifestRow
from backfill.serializers.manifest_row_serializer import ManifestColumn

GOOD_HASH = "a" * 64


def csv_bytes(*lines: str) -> bytes:
    """A manifest has no header row: four columns, always `sequence,key,external_id,content_hash`."""
    return "".join(line + "\n" for line in lines).encode()


class ParseManifestTests(SimpleTestCase):
    def test_parses_rows_in_the_order_given(self) -> None:
        data = csv_bytes(f"1,a/one.pdf,77,{GOOD_HASH}", "2,two.PDF,,")

        manifest = parse_manifest(data)

        self.assertEqual(
            manifest.rows,
            (
                ManifestRow(
                    sequence=1,
                    file_source_key="a/one.pdf",
                    external_attachment_id="77",
                    content_hash=GOOD_HASH,
                ),
                ManifestRow(
                    sequence=2,
                    file_source_key="two.PDF",
                    external_attachment_id="",
                    content_hash="",
                ),
            ),
        )

    def test_manifest_sha256_is_the_sha256_of_the_file(self) -> None:
        data = csv_bytes("1,one.pdf,,")

        self.assertEqual(parse_manifest(data).manifest_sha256, hashlib.sha256(data).hexdigest())

    def test_a_byte_order_mark_from_excel_is_ignored(self) -> None:
        data = b"\xef\xbb\xbf" + csv_bytes("1,one.pdf,,")

        self.assertEqual(parse_manifest(data).rows[0].file_source_key, "one.pdf")

    def test_a_key_containing_a_comma_can_be_quoted(self) -> None:
        manifest = parse_manifest(csv_bytes('1,"a, b/one.pdf",,'))

        self.assertEqual(manifest.rows[0].file_source_key, "a, b/one.pdf")

    def test_a_bad_cell_is_reported_with_its_row_and_field(self) -> None:
        with self.assertRaises(ManifestError) as caught:
            parse_manifest(csv_bytes("1,one.pdf,,", "2,two.txt,,"))

        message = str(caught.exception)
        self.assertIn("Row 2", message)
        self.assertIn("file_source_key", message)
        self.assertIn(".pdf", message)
        self.assertNotIn("Row 1", message)

    def test_every_bad_cell_in_a_row_is_reported(self) -> None:
        with self.assertRaises(ManifestError) as caught:
            parse_manifest(csv_bytes("x,two.txt,,"))

        message = str(caught.exception)
        self.assertIn("sequence", message)
        self.assertIn("file_source_key", message)

    def test_rejects_a_repeated_sequence_and_says_where_it_first_appeared(self) -> None:
        with self.assertRaises(ManifestError) as caught:
            parse_manifest(csv_bytes("1,one.pdf,,", "1,two.pdf,,"))

        self.assertIn("Row 2", str(caught.exception))
        self.assertIn("row 1", str(caught.exception))

    def test_rejects_a_repeated_key_and_says_where_it_first_appeared(self) -> None:
        with self.assertRaises(ManifestError) as caught:
            parse_manifest(csv_bytes("1,one.pdf,,", "2,sub/x.pdf,,", "3,one.pdf,,"))

        self.assertIn("Row 3", str(caught.exception))
        self.assertIn("row 1", str(caught.exception))

    def test_rejects_a_repeated_external_id_and_says_where_it_first_appeared(self) -> None:
        with self.assertRaises(ManifestError) as caught:
            parse_manifest(csv_bytes("1,one.pdf,77,", "2,two.pdf,78,", "3,three.pdf,77,"))

        self.assertIn("Row 3", str(caught.exception))
        self.assertIn("row 1", str(caught.exception))

    def test_blank_external_ids_may_repeat(self) -> None:
        manifest = parse_manifest(csv_bytes("1,one.pdf,,", "2,two.pdf,,"))

        self.assertEqual(len(manifest.rows), 2)

    @parameterized.expand(
        [
            ("too_few", "1,one.pdf"),
            ("too_many", "1,one.pdf,,,extra"),
            ("blank_line", ""),
        ]
    )
    def test_rejects_a_row_that_does_not_have_exactly_four_columns(
        self, _name: str, line: str
    ) -> None:
        with self.assertRaises(ManifestError) as caught:
            parse_manifest(csv_bytes(line))

        self.assertIn("Row 1", str(caught.exception))
        self.assertIn("4 columns", str(caught.exception))

    def test_a_header_row_is_refused_not_skipped(self) -> None:
        with self.assertRaises(ManifestError) as caught:
            parse_manifest(csv_bytes("sequence,key,external_id,content_hash", "1,one.pdf,,"))

        self.assertIn("Row 1", str(caught.exception))
        self.assertIn("sequence", str(caught.exception))

    def test_rejects_an_empty_manifest(self) -> None:
        with self.assertRaises(ManifestError):
            parse_manifest(b"")

    def test_rejects_text_that_is_not_utf8(self) -> None:
        with self.assertRaises(ManifestError) as caught:
            parse_manifest(b"1,caf\xe9.pdf,,\n")

        self.assertIn("UTF-8", str(caught.exception))

    def test_reports_every_problem_up_to_a_limit_so_one_pass_fixes_the_file(self) -> None:
        lines = [f"{n},bad{n}.txt,," for n in range(1, 31)]

        with self.assertRaises(ManifestError) as caught:
            parse_manifest(csv_bytes(*lines))

        message = str(caught.exception)
        self.assertIn("Row 1", message)
        self.assertIn("Row 10", message)
        self.assertNotIn("Row 11", message)
        self.assertIn("more problem", message)


class ManifestRowTests(SimpleTestCase):
    def test_has_one_field_per_manifest_column_in_file_order(self) -> None:
        # `ManifestRow(**validated_data)` and `BackfillRow(**asdict(row))` rely on this.
        self.assertEqual([field.name for field in fields(ManifestRow)], list(ManifestColumn))

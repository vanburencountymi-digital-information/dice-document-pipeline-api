import io
import struct
import warnings
import zipfile
from unittest.mock import patch

from django.test import SimpleTestCase
from parameterized import parameterized

from backfill.bundle.zip_reader import ZipReader, ZipReadError

CENTRAL_HEADER_SIGNATURE = b"PK\x01\x02"
# Where a central directory entry keeps flag bits, and the uncompressed size (zip format).
FLAG_BITS_OFFSET = 8
FILE_SIZE_OFFSET = 24


def make_zip(members: list[tuple[str, bytes]], compression: int = zipfile.ZIP_STORED) -> io.BytesIO:
    buffer = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "w", compression) as archive:
        warnings.simplefilter("ignore")  # a duplicate name is the point of one test
        for name, content in members:
            archive.writestr(name, content)
    buffer.seek(0)
    return buffer


def patch_central_header(data: bytes, offset: int, fmt: str, value: int) -> io.BytesIO:
    """Takes: a zip, where in its first central directory entry to write, a struct format and
    a value. Returns: the changed zip. Makes a header say something the member does not."""
    start = data.index(CENTRAL_HEADER_SIGNATURE) + offset
    size = struct.calcsize(fmt)
    patched = data[:start] + struct.pack(fmt, value) + data[start + size :]
    return io.BytesIO(patched)


class ZipReaderTests(SimpleTestCase):
    def test_it_lists_each_member_with_its_size(self) -> None:
        file = make_zip([("a.txt", b"12345"), ("b/c.txt", b"")])

        with ZipReader(file) as archive:
            self.assertEqual(archive.member_sizes(), {"a.txt": 5, "b/c.txt": 0})

    @parameterized.expand(
        [
            ("not_a_zip", io.BytesIO(b"this is not a zip file at all")),
            ("empty_file", io.BytesIO(b"")),
        ]
    )
    def test_a_file_that_is_not_a_zip_is_refused(self, _name: str, file: io.BytesIO) -> None:
        with (
            self.assertRaisesRegex(ZipReadError, "not an export zip"),
            ZipReader(file),
        ):
            pass

    def test_a_name_that_appears_twice_is_refused(self) -> None:
        file = make_zip([("a.txt", b"one"), ("a.txt", b"two")])

        with (
            ZipReader(file) as archive,
            self.assertRaisesRegex(ZipReadError, "more than once"),
        ):
            archive.member_sizes()

    def test_a_folder_entry_is_refused(self) -> None:
        file = make_zip([("files/", b""), ("a.txt", b"one")])

        with (
            ZipReader(file) as archive,
            self.assertRaisesRegex(ZipReadError, "folder"),
        ):
            archive.member_sizes()

    def test_an_encrypted_member_is_refused(self) -> None:
        file = patch_central_header(
            make_zip([("a.txt", b"one")]).getvalue(), FLAG_BITS_OFFSET, "<H", 0x1
        )

        with (
            ZipReader(file) as archive,
            self.assertRaisesRegex(ZipReadError, "password"),
        ):
            archive.member_sizes()

    def test_a_compression_method_it_cannot_read_is_refused(self) -> None:
        file = make_zip([("a.txt", b"one")], compression=zipfile.ZIP_BZIP2)

        with (
            ZipReader(file) as archive,
            self.assertRaisesRegex(ZipReadError, "compression"),
        ):
            archive.member_sizes()

    def test_a_member_name_in_a_message_cannot_carry_control_characters(self) -> None:
        file = make_zip([("a\x1b[31m.txt", b"one"), ("a\x1b[31m.txt", b"two")])

        with (
            ZipReader(file) as archive,
            self.assertRaises(ZipReadError) as caught,
        ):
            archive.member_sizes()

        self.assertNotIn("\x1b", str(caught.exception))

    # --- read: small members, held in memory ------------------------------------------

    def test_read_returns_the_member(self) -> None:
        with ZipReader(make_zip([("m.json", b'{"a": 1}')])) as archive:
            self.assertEqual(archive.read("m.json", limit=100), b'{"a": 1}')

    def test_read_refuses_a_member_the_header_says_is_over_the_limit(self) -> None:
        with (
            ZipReader(make_zip([("m.json", b"x" * 101)])) as archive,
            self.assertRaisesRegex(ZipReadError, "larger than"),
        ):
            archive.read("m.json", limit=100)

    def test_read_refuses_a_member_that_is_not_there(self) -> None:
        with (
            ZipReader(make_zip([("a.txt", b"1")])) as archive,
            self.assertRaisesRegex(ZipReadError, "missing"),
        ):
            archive.read("m.json", limit=100)

    # --- chunks: PDFs, streamed ---------------------------------------------------------

    def test_chunks_yield_the_whole_member_in_pieces(self) -> None:
        content = b"abcdefghij" * 5
        with ZipReader(make_zip([("a.pdf", content)])) as archive:
            chunks = list(archive.chunks("a.pdf", expected_size=50, chunk_bytes=20))

        self.assertEqual([len(chunk) for chunk in chunks], [20, 20, 10])
        self.assertEqual(b"".join(chunks), content)

    def test_chunks_refuse_a_member_whose_size_is_not_the_expected_one(self) -> None:
        with (
            ZipReader(make_zip([("a.pdf", b"x" * 50)])) as archive,
            self.assertRaisesRegex(ZipReadError, "size"),
        ):
            list(archive.chunks("a.pdf", expected_size=49))

    def test_chunks_refuse_a_compressed_member(self) -> None:
        # PDFs are stored as they are (ADR 0047). A compressed one could be a zip bomb: tiny in
        # the file, huge when read. A stored one cannot.
        file = make_zip([("a.pdf", b"\0" * 1000)], zipfile.ZIP_DEFLATED)

        with (
            ZipReader(file) as archive,
            self.assertRaisesRegex(ZipReadError, "compressed"),
        ):
            list(archive.chunks("a.pdf", expected_size=1000))

    def test_chunks_refuse_a_member_whose_header_understates_its_size(self) -> None:
        data = make_zip([("a.pdf", b"x" * 50)]).getvalue()
        file = patch_central_header(data, FILE_SIZE_OFFSET, "<I", 10)

        with ZipReader(file) as archive, self.assertRaises(ZipReadError):
            list(archive.chunks("a.pdf", expected_size=10))

    @parameterized.expand(
        [
            ("more_than_the_header_says", b"x" * 100, "more than"),
            ("less_than_the_header_says", b"x" * 5, "holds 5 bytes"),
        ]
    )
    def test_chunks_check_what_the_library_returns_not_only_what_it_should(
        self, _name: str, returned: bytes, message: str
    ) -> None:
        # `zipfile` itself stops at the header's size today; these guards must hold without it.
        file = make_zip([("a.pdf", b"x" * 10)])  # built first: writing a zip uses `open` too
        with (
            ZipReader(file) as archive,
            patch(
                "backfill.bundle.zip_reader.zipfile.ZipFile.open",
                autospec=True,
                return_value=io.BytesIO(returned),
            ),
            self.assertRaisesRegex(ZipReadError, message),
        ):
            list(archive.chunks("a.pdf", expected_size=10, chunk_bytes=4))

    def test_chunks_refuse_a_member_with_a_wrong_checksum(self) -> None:
        data = bytearray(make_zip([("a.pdf", b"x" * 50)]).getvalue())
        data[data.index(b"x" * 50)] ^= 0xFF  # damage one stored byte; the CRC no longer fits

        with (
            ZipReader(io.BytesIO(bytes(data))) as archive,
            self.assertRaisesRegex(ZipReadError, "damaged"),
        ):
            list(archive.chunks("a.pdf", expected_size=50))

    def test_reading_without_entering_is_a_programming_error(self) -> None:
        archive = ZipReader(make_zip([("a.txt", b"1")]))

        with self.assertRaises(AssertionError):
            archive.member_sizes()

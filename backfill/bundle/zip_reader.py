"""Reads an export zip with the standard library's `zipfile` (ADR 0047, ADR 0048). The only code
that touches `zipfile`.

A bundle comes from a file the import does not control, so nothing here extracts a member to
disk by name or trusts a size in a header: every read is capped at a size the caller names, and
a PDF must be stored as it is, so it cannot be a zip bomb (tiny in the file, huge when read).
"""

import zipfile
import zlib
from collections.abc import Iterator
from types import TracebackType
from typing import IO, Self

from backfill.chunk_hasher import COPY_CHUNK_BYTES
from backfill.sanitize_text import quoted

# Stored as is (PDFs) or deflated (the manifest): what the export writes. Anything else is not
# a bundle of ours, and `zipfile` would only fail on it later.
READABLE_COMPRESSION = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
ENCRYPTED_FLAG = 0x1
# What `zipfile` raises for a member that does not decompress or whose checksum fails.
_DAMAGED_MEMBER_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    NotImplementedError,
    RuntimeError,
)


class ZipReadError(Exception):
    """The zip cannot be read safely. The message is plain English; any member name in it goes
    through `sanitize_text.quoted`, so a name with control characters cannot change what the
    terminal shows."""


class ZipReader:
    """An export bundle's zip, open for reading: `with ZipReader(file) as archive:`.

    Takes a seekable binary file, so the caller decides where it comes from (a local file, or
    one read from storage).
    """

    def __init__(self, file: IO[bytes]) -> None:
        self._file = file
        self._archive: zipfile.ZipFile | None = None

    def __enter__(self) -> Self:
        try:
            self._archive = zipfile.ZipFile(self._file)
        except (zipfile.BadZipFile, EOFError):
            raise ZipReadError("This is not an export zip, or the file is damaged.") from None
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._archive is not None:
            self._archive.close()
            self._archive = None

    def member_sizes(self) -> dict[str, int]:
        """Returns: each member's name and its uncompressed size, as the zip's own headers
        say. Raises `ZipReadError` if a name appears twice, a member is a folder or is
        encrypted, or one is compressed in a way an export never uses."""
        sizes: dict[str, int] = {}
        for info in self._open_archive().infolist():
            name = info.filename
            if name in sizes:
                raise ZipReadError(f"The export zip holds the name {quoted(name)} more than once.")
            if info.is_dir():
                raise ZipReadError(f"The export zip holds a folder entry, {quoted(name)}.")
            if info.flag_bits & ENCRYPTED_FLAG:
                raise ZipReadError(
                    f"The member {quoted(name)} needs a password; an export zip is never encrypted."
                )
            if info.compress_type not in READABLE_COMPRESSION:
                raise ZipReadError(f"The member {quoted(name)} uses a compression we do not read.")
            sizes[name] = info.file_size
        return sizes

    def read(self, name: str, *, limit: int) -> bytes:
        """Takes: a member's name and the most bytes to accept. Returns: its content. Raises
        `ZipReadError` if it is missing, larger than `limit` (by its header, or in fact),
        or damaged."""
        info = self._info(name)
        # The checks on sizes here and in `chunks` are defence in depth: `zipfile` stops at the
        # header's size itself and reports the difference as a bad checksum, but these hold
        # even if a release of it stopped doing that (tests make it return too much and too little).
        if info.file_size > limit:
            raise ZipReadError(f"The member {quoted(name)} is larger than {limit} bytes.")
        try:
            with self._open_archive().open(info) as member:
                # One byte past the limit, so a header that understates the size is noticed.
                content = member.read(limit + 1)
        except _DAMAGED_MEMBER_ERRORS as error:
            raise self._damaged(name) from error
        if len(content) > limit:
            raise ZipReadError(f"The member {quoted(name)} is larger than {limit} bytes.")
        return content

    def chunks(
        self, name: str, *, expected_size: int, chunk_bytes: int = COPY_CHUNK_BYTES
    ) -> Iterator[bytes]:
        """Takes: a member's name, the exact size it must have, and a chunk size. Yields: its
        content in chunks. Raises `ZipReadError` if the member is compressed, if its size
        is not `expected_size`, by its header or in fact (never reading more than one byte past
        it), or if it is damaged."""
        info = self._info(name)
        if info.compress_type != zipfile.ZIP_STORED:
            raise ZipReadError(
                f"The member {quoted(name)} is compressed; the PDFs in an export zip are stored as "
                "they are."
            )
        # The validator compared this size with the manifest already; it is checked again here
        # because this class never trusts its caller to have done so.
        if info.file_size != expected_size:
            raise ZipReadError(
                f"The member {quoted(name)} has a size of {info.file_size} bytes, not the "
                f"{expected_size} the manifest says."
            )
        total = 0
        try:
            with self._open_archive().open(info) as member:
                while True:
                    chunk = member.read(min(chunk_bytes, expected_size - total + 1))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > expected_size:
                        raise ZipReadError(
                            f"The member {quoted(name)} holds more than the {expected_size} bytes "
                            "its header says."
                        )
                    yield chunk
        except _DAMAGED_MEMBER_ERRORS as error:
            raise self._damaged(name) from error
        if total != expected_size:
            raise ZipReadError(
                f"The member {quoted(name)} holds {total} bytes, not the {expected_size} its "
                "header says."
            )

    def _open_archive(self) -> zipfile.ZipFile:
        """Returns: the open zip. Only valid inside `with`."""
        assert self._archive is not None, "Use the reader inside `with`."
        return self._archive

    def _info(self, name: str) -> zipfile.ZipInfo:
        """Takes: a member's name. Returns: its header, or raises `ZipReadError` if the
        zip has no such member."""
        try:
            return self._open_archive().getinfo(name)
        except KeyError:
            raise ZipReadError(
                f"The member {quoted(name)} is missing from the export zip."
            ) from None

    @staticmethod
    def _damaged(name: str) -> ZipReadError:
        """Takes: a member's name. Returns: the error to raise for one that cannot be read."""
        return ZipReadError(f"The member {quoted(name)} is damaged and cannot be read.")

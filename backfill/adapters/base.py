from abc import abstractmethod
from typing import BinaryIO

from remediation.adapters.base import Adapter, AdapterError

INVALID_KEY_REASON = "Invalid key."


class FileReadError(AdapterError):
    """A manifest key could not be read. The message is a short reason that is safe to
    store in `BackfillRow.error` (no paths, endpoints or raw boto3 text)."""


class FileReaderAdapter(Adapter):
    """Base class for how `local_backfill` reads a PDF by its manifest key (from a local
    folder or an S3/R2 bucket). Read-only: it never writes to where it reads from."""

    def open(self, key: str) -> BinaryIO:
        """Takes: a manifest key. Returns: the file, open for binary reading (the caller
        closes it). Raises `FileReadError` with a short reason on any failure.
        The key check lives here, not in each source, so a new adapter cannot skip it."""
        self._reject_unsafe_key(key)
        return self._open(key)

    @abstractmethod
    def _open(self, key: str) -> BinaryIO:
        """Takes: a key that already passed the safety check. Same contract as `open`."""

    @staticmethod
    def _reject_unsafe_key(key: str) -> None:
        """Takes: a manifest key. Raises `FileReadError` if it is empty or could
        leave the source or name a file two ways: an absolute path, a `..`, `.` or empty
        segment (`a//b`), a backslash or a null byte."""
        if (
            not key
            or key.startswith("/")
            or "\\" in key
            or "\x00" in key
            or {"", ".", ".."} & set(key.split("/"))
        ):
            raise FileReadError(INVALID_KEY_REASON)

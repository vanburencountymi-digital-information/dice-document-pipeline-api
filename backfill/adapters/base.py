import unicodedata
from abc import abstractmethod
from pathlib import PurePosixPath
from typing import BinaryIO

from remediation.adapters.base import Adapter, AdapterError

INVALID_KEY_REASON = "Invalid key."
# Unicode categories refused in a key: control characters (C0, DEL and C1) and the line and
# paragraph separators (U+2028, U+2029). Not `str.isprintable`, which would also refuse
# ordinary spaces such as a non-breaking space that real file names can contain.
_CONTROL_CATEGORIES = frozenset({"Cc", "Zl", "Zp"})
# What `FileReaderAdapter.reject_unsafe_key` refuses, in words, for messages to the operator.
UNSAFE_KEY_HELP = (
    "a relative path, not empty, with no '..', '.' or empty part (a//b), no leading '/', "
    "no backslash and no control characters"
)


class FileReadError(AdapterError):
    """A manifest key could not be read. The message is a short reason that is safe to
    store in `BackfillRow.error` (no paths, endpoints or raw boto3 text)."""


class FileReaderAdapter(Adapter):
    """Base class for how `remediate_manifest_pdfs_local` reads a PDF by its manifest key (from a local
    folder or an S3/R2 bucket). Read-only: it never writes to where it reads from."""

    def open(self, key: str) -> BinaryIO:
        """Takes: a manifest key. Returns: the file, open for binary reading (the caller
        closes it). Raises `FileReadError` with a short reason on any failure.
        The key check lives here, not in each source, so a new adapter cannot skip it."""
        self.reject_unsafe_key(key)
        return self._open(key)

    @abstractmethod
    def _open(self, key: str) -> BinaryIO:
        """Takes: a key that already passed the safety check. Same contract as `open`."""

    @staticmethod
    def filename_for_key(key: str) -> str:
        """Takes: a manifest key. Returns: the file name it is stored under (its last part).
        The manifest check and the upload both use this, so they cannot disagree."""
        return PurePosixPath(key).name

    @staticmethod
    def reject_unsafe_key(key: str) -> None:
        """Takes: a manifest key. Raises `FileReadError` if it is empty or could leave the
        source or name a file two ways: see `UNSAFE_KEY_HELP`. Control characters are refused
        too, because a key ends up in logs and in a stored file name."""
        if (
            not key
            or key.startswith("/")
            or "\\" in key
            or any(unicodedata.category(char) in _CONTROL_CATEGORIES for char in key)
            or {"", ".", ".."} & set(key.split("/"))
        ):
            raise FileReadError(INVALID_KEY_REASON)

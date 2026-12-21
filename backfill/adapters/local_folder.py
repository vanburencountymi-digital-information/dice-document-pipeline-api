from pathlib import Path
from typing import BinaryIO

from backfill.adapters.base import INVALID_KEY_REASON, FileReaderAdapter, FileReadError


class FolderAdapter(FileReaderAdapter):
    """Reads manifest keys as paths under one root folder."""

    def __init__(self, root: str | Path) -> None:
        """Takes: the folder every key is read from."""
        # Resolved once so symlinks in the root itself do not move the boundary.
        self._root = Path(root).resolve()

    @property
    def name(self) -> str:
        return "Folder Adapter"

    def _open(self, key: str) -> BinaryIO:
        """Takes: a key relative to the root. Returns: the file, open for reading.
        Raises: `FileReadError` if the key leaves the root (`..`, an absolute path,
        or a symlink pointing out), or is not a readable file."""
        try:
            path = (self._root / key).resolve()
        except (ValueError, OSError):
            raise FileReadError(INVALID_KEY_REASON) from None
        # Second layer after the base class's key check: `resolve()` follows symlinks, so this sees
        # where the key really lands (a link inside the root that points out).
        if not path.is_relative_to(self._root):
            raise FileReadError("Key is outside the source folder.")
        if not path.is_file():
            raise FileReadError("File not found in the source folder.")
        try:
            return path.open("rb")
        except OSError:
            raise FileReadError("File could not be read.") from None

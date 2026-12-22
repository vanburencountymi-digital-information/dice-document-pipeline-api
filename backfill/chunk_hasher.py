"""Hashing a file as it is read in chunks, shared by the export (which copies a PDF into the
bundle) and the import (which checks one in it), so both hash and count the same way."""

import hashlib

# How much of a PDF is read at a time, so a large one is never held whole in memory.
COPY_CHUNK_BYTES = 1024 * 1024


class ChunkHasher:
    """The SHA-256 and size of the chunks fed to it, one `update` per chunk. `size` is the number
    of bytes fed so far."""

    def __init__(self) -> None:
        self._hasher = hashlib.sha256()
        self.size = 0

    def update(self, chunk: bytes) -> None:
        """Takes: the next chunk of the file. Returns: nothing."""
        self._hasher.update(chunk)
        self.size += len(chunk)

    @property
    def sha256(self) -> str:
        """The SHA-256 of everything fed so far, as lowercase hex."""
        return self._hasher.hexdigest()

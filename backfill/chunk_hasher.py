"""Hashing a file as it is read in chunks, shared by the export (which copies a PDF into the
bundle) and the import (which checks one in it), so both hash and count the same way."""

import hashlib
from collections.abc import Iterable
from typing import IO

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


def hash_chunks(chunks: Iterable[bytes], copy_to: IO[bytes] | None = None) -> ChunkHasher:
    """Takes: a file's chunks, and optionally a file to write each chunk to as it goes. Returns:
    the hasher fed with all of them. The one loop the export (copying into a bundle), the
    validator (checking one) and the import (staging one) share."""
    hasher = ChunkHasher()
    for chunk in chunks:
        hasher.update(chunk)
        if copy_to is not None:
            copy_to.write(chunk)
    return hasher

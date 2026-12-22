"""Writes an import's PDFs to storage (ADR 0048). One instance is one import pass: it remembers
which final PDFs it wrote, so `remove_written_finals` can undo exactly those."""

import logging
import tempfile
from dataclasses import dataclass

from django.core.files import File
from django.core.files.storage import Storage, default_storage

from backfill.bundle.layout import FileRole
from backfill.bundle.types import BundleFile, ImportedResult
from backfill.bundle.zip_reader import ZipReader
from backfill.chunk_hasher import hash_chunks
from backfill.import_errors import ImportRefused
from backfill.sanitize_text import printable, printable_repr, quoted
from remediation.build_storage_paths import (
    IMPORTED_STEP,
    build_original_path,
    build_step_output_dir,
)

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class StoredPaths:
    """Where one document's PDFs are in storage. `final` is empty when there is none."""

    original: str
    final: str


class PdfStorageWriterAdapter:
    """Copies PDFs out of an open bundle into storage, and removes the finals it wrote."""

    def __init__(self, storage: Storage | None = None) -> None:
        """Takes: optionally the storage to write to (default: the project's)."""
        self._storage = storage or default_storage
        self._written_finals: list[str] = []

    @property
    def written_finals(self) -> list[str]:
        """Returns: a copy of the final PDFs this instance has written (or started to), in order."""
        return list(self._written_finals)

    def store_document(
        self, archive: ZipReader, result: ImportedResult, service_account_id: int
    ) -> StoredPaths:
        """Takes: the open bundle, one document and its account's id. Copies the document's PDFs
        into storage. Returns: where they are. Raises `ImportRefused` if a PDF is no longer the
        one the manifest describes, or storage is being written by something else."""
        remediation = result.remediation
        original = result.files[FileRole.ORIGINAL]
        assert original is not None, "the validator refuses a document with no original"
        original_path = build_original_path(
            service_account_id, remediation.content_hash, remediation.original_filename
        )
        # The original's path is shared with normal submits of the same file, so one that is
        # already there is left alone, and this class never deletes one.
        if not self._storage.exists(original_path):
            self._copy(archive, original, original_path)

        final = result.files[FileRole.FINAL]
        if final is None:
            return StoredPaths(original=original_path, final="")
        if final.sha256 == original.sha256:
            return StoredPaths(original=original_path, final=original_path)
        final_path = (
            build_step_output_dir(
                service_account_id, remediation.content_hash, remediation.id, IMPORTED_STEP
            )
            + remediation.original_filename
        )
        # Remembered before the write, so a half-written file is cleaned up too.
        self._written_finals.append(final_path)
        # No row owns this id yet, so a file here is left by a crashed run: replace it.
        if self._storage.exists(final_path):
            self._storage.delete(final_path)
        self._copy(archive, final, final_path)
        return StoredPaths(original=original_path, final=final_path)

    def remove_written_finals(self) -> None:
        """Returns: nothing. Deletes the finals this instance wrote. A failed delete is logged,
        not raised, so the failure being cleaned up is the one that is reported. Never touches
        an original."""
        for path in self._written_finals:
            try:
                self._storage.delete(path)
            except Exception as error:
                # The path holds a file name from the zip, so it is made printable first.
                LOGGER.warning(
                    "Could not delete %s after a failed import: %s",
                    printable(path),
                    printable_repr(error),
                )

    def _copy(self, archive: ZipReader, file: BundleFile, path: str) -> None:
        """Takes: the open bundle, a PDF in it and a storage path. Returns: nothing. Stores the
        PDF there, but only after reading all of it and finding it is still the PDF the manifest
        describes, so a PDF changed since the checks never reaches storage. Raises
        `ImportRefused` if it changed."""
        with tempfile.TemporaryFile() as staged:
            hasher = hash_chunks(archive.chunks(file.path, expected_size=file.size), copy_to=staged)
            if hasher.sha256 != file.sha256 or hasher.size != file.size:
                raise ImportRefused(
                    "A PDF in the export zip changed after it was checked, so nothing was imported."
                )
            staged.seek(0)
            saved = self._storage.save(path, File(staged))
        if saved != path:
            # Storage picked another name: something wrote this path just now.
            self._storage.delete(saved)
            raise ImportRefused(
                f"Another process is writing to {quoted(path)}, so nothing was imported."
            )

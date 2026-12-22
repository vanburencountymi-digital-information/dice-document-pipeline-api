import hashlib
import json
import os
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.files.storage import Storage, default_storage
from django.utils import timezone

from accounts.models import ServiceAccount
from backfill.export_format import (
    BUNDLE_FILE_MODE,
    PARTIAL_SUFFIX,
    BundleFile,
    BundleManifest,
    BundleMember,
    BundleVersions,
    ExportedResult,
    FileRole,
)
from backfill.lock import BackfillLock
from backfill.serializers import ExportManifestSerializer
from common.db import repeatable_read_snapshot
from remediation.models import Remediation
from remediation.services.remediation_service import RemediationService

COPY_CHUNK_BYTES = 1024 * 1024


class ExportError(Exception):
    """The export cannot make a trustworthy bundle. The message says why, in plain words."""


@dataclass(frozen=True)
class ExportResult:
    """What an export made. `skipped_unfinished` is (content_hash, status) for each document
    whose latest attempt was still queued or running, so it was left out."""

    output: Path
    exported: int
    skipped_unfinished: list[tuple[str, str]]


class ExportService:
    """Writes one service account's finished results to a bundle: one zip file (ADR 0047).

    Plain writer: it reads rows and stored PDFs and writes files. It changes nothing in the
    database or in storage.
    """

    def __init__(
        self,
        *,
        ocr_package_version: str,
        pipeline_version: str | None = None,
        remediation_service: RemediationService | None = None,
        storage: Storage | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """Takes: the installed `opendataloader-pdf` version (recorded in the bundle), and
        optionally the release tag every result must come from (default: this one,
        `settings.PIPELINE_VERSION`), the remediation service, the storage the PDFs are read
        from and the clock."""
        self._ocr_package_version = ocr_package_version
        self._pipeline_version = pipeline_version or settings.PIPELINE_VERSION
        self._remediations = remediation_service or RemediationService()
        self._storage = storage or default_storage
        self._now = now or timezone.now

    def export(self, service_account: ServiceAccount, output: Path) -> ExportResult:
        """Takes: an account and the path of a zip file that does not exist yet. Returns: what
        was written.

        Takes the backfill lock, so it cannot run beside `local_backfill` (`BackfillLocked`).
        The zip is built as `<output>.partial` and renamed when whole, so nothing that looks
        finished is ever half-written. Raises `ExportError`, leaving no bundle, if there is
        nothing finished to export, a result ran under another pipeline version, a stored PDF is
        missing, or an original does not match its `content_hash`.
        """
        partial = output.with_name(output.name + PARTIAL_SUFFIX)

        with BackfillLock() as lock:
            # Checked inside the lock: a run that waited behind another must see its result.
            self._refuse_existing(output, partial)
            finished, unfinished = self._read_finished(service_account)
            self._write_atomically(
                service_account, finished, len(unfinished), output, partial, lock
            )

        return ExportResult(
            output=output,
            exported=len(finished),
            skipped_unfinished=[
                (remediation.content_hash, remediation.status) for remediation in unfinished
            ],
        )

    def _read_finished(
        self, service_account: ServiceAccount
    ) -> tuple[list[Remediation], list[Remediation]]:
        """Takes: an account. Returns: (finished, unfinished): each document's latest attempt,
        split by whether it is done. Raises `ExportError` if nothing is finished or the finished
        ones ran under different pipeline versions."""
        # One snapshot for the rows and their steps and results, closed before the slow file
        # copying so no transaction stays open through it.
        with repeatable_read_snapshot():
            latest = self._remediations.latest_attempts_with_results(service_account)
        finished, unfinished = self._split_by_finished(latest)
        if not finished:
            raise ExportError("There are no finished results to export for this service account.")
        self._refuse_mixed_versions(finished)
        return finished, unfinished

    def _write_atomically(
        self,
        service_account: ServiceAccount,
        finished: list[Remediation],
        unfinished_count: int,
        output: Path,
        partial: Path,
        lock: BackfillLock,
    ) -> None:
        """Takes: the account, the finished rows, how many documents were left out, the final
        path, its temporary twin and the held lock. Writes the zip to `partial` and renames it
        to `output` only when whole and on disk; on any failure the partial file is removed."""
        # Created before the `try`, and refusing a file that already exists, so cleanup never
        # removes a file this run did not make. Owner-only: the PDFs can be sensitive.
        partial.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, BUNDLE_FILE_MODE)
        renamed = False
        try:
            with (
                os.fdopen(descriptor, "wb") as target,
                # PDFs are already compressed, so they are stored as they are.
                zipfile.ZipFile(target, "w", zipfile.ZIP_STORED, allowZip64=True) as bundle,
            ):
                self._write_bundle(service_account, finished, unfinished_count, bundle, lock)
                bundle.close()
                # On disk before it gets its final name: after a crash, a file with that name
                # must be a whole zip, not a short one.
                target.flush()
                os.fsync(target.fileno())
            # Last checks, right before the rename: a lost lock means `local_backfill` may have
            # run since we read, and `rename` would silently replace a file made meanwhile.
            lock.assert_held()
            self._refuse_existing(output, None)
            partial.rename(output)
            renamed = True
            self._sync_folder(output.parent)
        except BaseException:
            # BaseException on purpose: Ctrl-C during a long copy must also remove the partial
            # file, or the next run refuses to start because it is there.
            partial.unlink(missing_ok=True)
            if renamed:
                # Failed after the rename (the folder sync): the command reports failure, so
                # no bundle may be left under the final name. It is ours: we just made it.
                output.unlink(missing_ok=True)
            raise

    @staticmethod
    def _sync_folder(folder: Path) -> None:
        """Takes: a folder. Makes a rename inside it survive a crash."""
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @staticmethod
    def _refuse_existing(output: Path, partial: Path | None) -> None:
        """Takes: the output file and, if it should be checked too, its temporary twin.
        Raises `ExportError` if either exists."""
        if output.exists():
            raise ExportError(f"{output} already exists. Choose a new file name.")
        if partial is not None and partial.exists():
            raise ExportError(
                f"{partial} is left over from an earlier export. Delete it, then run again."
            )

    @staticmethod
    def _split_by_finished(
        latest: list[Remediation],
    ) -> tuple[list[Remediation], list[Remediation]]:
        """Takes: each document's latest attempt. Returns: (finished, unfinished). An older
        attempt is never exported in place of a newer one that is not finished."""
        finished = [remediation for remediation in latest if remediation.is_finished]
        unfinished = [remediation for remediation in latest if not remediation.is_finished]
        return finished, unfinished

    def _refuse_mixed_versions(self, rows: list[Remediation]) -> None:
        """Takes: the rows to export. Raises `ExportError` unless all ran under this release."""
        found = sorted({remediation.pipeline_version for remediation in rows})
        if found != [self._pipeline_version]:
            raise ExportError(
                f"Every result must come from this pipeline version ({self._pipeline_version}), "
                f"but the results are from: {', '.join(v or '(none)' for v in found)}. "
                "Run the backfill again on one release."
            )

    def _write_bundle(
        self,
        service_account: ServiceAccount,
        finished: list[Remediation],
        unfinished_count: int,
        bundle: zipfile.ZipFile,
        lock: BackfillLock,
    ) -> None:
        """Takes: the account, the finished rows, how many unfinished documents were left out,
        the zip being written, and the held lock. Copies each PDF in, then writes the manifest
        last, so a zip with a manifest is a whole one.
        Raises `BackfillLockLost` if the lock is lost part-way (`local_backfill` could then run)."""
        results: list[ExportedResult] = []
        for remediation in finished:
            lock.assert_held()
            results.append(ExportedResult(remediation, self._copy_result_pdfs(remediation, bundle)))

        manifest = self._build_manifest(service_account, results, unfinished_count)
        content = ExportManifestSerializer(manifest).data
        bundle.writestr(
            self._member_info(BundleMember.MANIFEST, zipfile.ZIP_DEFLATED),
            json.dumps(content, indent=2).encode("utf-8"),
        )

    def _member_info(self, name: str, compress_type: int) -> zipfile.ZipInfo:
        """Takes: a member's name and how to store it. Returns: its zip entry, dated at the
        export time and marked owner-only for whoever unzips it."""
        info = zipfile.ZipInfo(name, date_time=self._now().timetuple()[:6])
        info.compress_type = compress_type
        info.external_attr = BUNDLE_FILE_MODE << 16
        return info

    def _build_manifest(
        self,
        service_account: ServiceAccount,
        results: list[ExportedResult],
        unfinished_count: int,
    ) -> BundleManifest:
        """Takes: the account, the documents exported and how many were left out.
        Returns: what the manifest will say."""
        return BundleManifest(
            exported_at=self._now(),
            service_account=service_account,
            versions=BundleVersions(
                pipeline=self._pipeline_version,
                opendataloader_pdf=self._ocr_package_version,
                verapdf=self._verapdf_versions([result.remediation for result in results]),
            ),
            unfinished_documents_skipped=unfinished_count,
            remediations=results,
        )

    @staticmethod
    def _verapdf_versions(rows: list[Remediation]) -> list[str]:
        """Takes: the exported rows. Returns: each veraPDF version found on their results, once,
        sorted."""
        return sorted(
            {
                result.verapdf_version
                for remediation in rows
                for result in remediation.verification_results.all()
                if result.verapdf_version
            }
        )

    def _copy_result_pdfs(
        self, remediation: Remediation, bundle: zipfile.ZipFile
    ) -> dict[FileRole, BundleFile | None]:
        """Takes: a result and the zip being written. Copies its original and final PDFs in.
        Returns: each one's entry (None for a final that does not exist).
        Raises `ExportError` if a file is missing or the original does not match its hash."""
        original = self._copy_and_hash_pdf(
            remediation, remediation.source_pdf_uri, FileRole.ORIGINAL, bundle
        )
        if original.sha256 != remediation.content_hash:
            raise ExportError(
                f"The original PDF of result {remediation.id} does not match its recorded hash."
            )
        final = None
        if remediation.final_output_uri:
            final = self._copy_and_hash_pdf(
                remediation, remediation.final_output_uri, FileRole.FINAL, bundle
            )
        return {FileRole.ORIGINAL: original, FileRole.FINAL: final}

    def _copy_and_hash_pdf(
        self, remediation: Remediation, uri: str, role: FileRole, bundle: zipfile.ZipFile
    ) -> BundleFile:
        """Takes: a result, a storage location, which PDF it is and the zip being written.
        Copies the file in chunks, so a large PDF is never held whole in memory.
        Returns: its entry. Raises `ExportError` if storage has no such file."""
        path = f"{BundleMember.FILES_DIR}/{remediation.id}/{role.filename}"
        try:
            source = self._storage.open(uri, "rb")
        except FileNotFoundError:
            # Only the storage read says "missing"; a problem writing here is a different error.
            raise ExportError(f"A stored PDF for result {remediation.id} is missing.") from None
        hasher = hashlib.sha256()
        size = 0
        # `force_zip64`: the size is not known up front, and a PDF over 4 GB must still fit.
        with (
            source,
            bundle.open(
                self._member_info(path, zipfile.ZIP_STORED), "w", force_zip64=True
            ) as target,
        ):
            for chunk in source.chunks(COPY_CHUNK_BYTES):
                hasher.update(chunk)
                target.write(chunk)
                size += len(chunk)
        return BundleFile(path, hasher.hexdigest(), size)

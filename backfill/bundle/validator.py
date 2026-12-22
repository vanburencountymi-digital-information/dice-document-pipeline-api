"""Checks an export bundle completely and returns what it holds. Writes nothing (ADR 0048).

The bundle is a file the import does not control, so it is checked completely before anything
is stored: the zip itself, then the manifest, then which account and release it is for, then
every document, then that the zip holds exactly the PDFs the manifest lists and each one's
SHA-256 and size are the ones it gives. The first problem stops the read with a `BundleError`
whose message is plain English.
"""

import json
import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import IO, Any

from django.conf import settings
from django.utils import timezone

from accounts.models import ServiceAccount
from backfill.bundle.layout import (
    BUNDLE_FORMAT_VERSION,
    AccountKey,
    BundleManifestKey,
    BundleMember,
    EntryKey,
    FileRole,
    VersionKey,
)
from backfill.bundle.types import (
    BundleFile,
    BundleVersions,
    ImportedArtifact,
    ImportedRemediation,
    ImportedResult,
    ImportedScore,
    ImportedVerificationResult,
)
from backfill.bundle.zip_reader import ZipReader, ZipReadError
from backfill.chunk_hasher import ChunkHasher
from backfill.format_problem_list import describe_problems
from backfill.sanitize_text import printable_repr, quoted
from backfill.serializers.import_bundle_serializer import (
    NOW_CONTEXT_KEY,
    ImportBundleHeaderSerializer,
    ImportBundleSerializer,
)

# A manifest holds one entry per document, with its error texts and failed rules. It is deflated,
# so a few hundred KB of zip can hold this much, and Python's JSON reader then needs about 25
# times as much memory (measured on `{},` repeated): 64 MiB is about 1.6 GB at most. A guess at
# "more than any real export"; the rehearsal on a real export (DIC-3170) should set it.
MAX_MANIFEST_BYTES = 64 * 1024 * 1024


class BundleError(Exception):
    """The bundle cannot be imported. The message says why, in plain words."""


@dataclass(frozen=True)
class ImportBundle:
    """A bundle that passed every check: when it was made, what made it, how many unfinished
    documents the export left out, and its documents."""

    exported_at: datetime
    versions: BundleVersions
    unfinished_documents_skipped: int
    results: list[ImportedResult]


@dataclass(frozen=True)
class _Header:
    """What `manifest.json` says about the bundle as a whole, once checked."""

    exported_at: datetime
    versions: BundleVersions
    unfinished_documents_skipped: int


class BundleValidator:
    """Checks one bundle for one target service account, and returns what it holds once every
    check has passed. See the module docstring."""

    def __init__(
        self,
        *,
        pipeline_version: str | None = None,
        now: Callable[[], datetime] | None = None,
        max_manifest_bytes: int = MAX_MANIFEST_BYTES,
    ) -> None:
        """Takes: optionally the release a bundle must come from (default: this one,
        `settings.PIPELINE_VERSION`), the clock, and the largest manifest to accept."""
        self._pipeline_version = pipeline_version or settings.PIPELINE_VERSION
        self._now = now or timezone.now
        self._max_manifest_bytes = max_manifest_bytes

    def validate(self, file: IO[bytes], target: ServiceAccount) -> ImportBundle:
        """Takes: the bundle as a seekable binary file, and the account it is being loaded into.
        Returns: the checked bundle. Raises `BundleError` for the first problem found."""
        try:
            with ZipReader(file) as archive:
                sizes = archive.member_sizes()
                raw = self._load_manifest(archive, sizes)
                header = self._check_header(raw, target)
                results = self._read_documents(raw, header.versions.pipeline)
                self._check_members(sizes, results)
                self._check_pdfs(archive, results)
        except ZipReadError as error:
            raise BundleError(str(error)) from None
        return ImportBundle(
            exported_at=header.exported_at,
            versions=header.versions,
            unfinished_documents_skipped=header.unfinished_documents_skipped,
            results=results,
        )

    def _load_manifest(self, archive: ZipReader, sizes: dict[str, int]) -> dict[str, Any]:
        """Takes: the open zip and its member sizes. Returns: `manifest.json` as parsed JSON."""
        name = BundleMember.MANIFEST.value
        if name not in sizes:
            raise BundleError(f"The export zip has no {name}.")
        if sizes[name] > self._max_manifest_bytes:
            raise BundleError(
                f"{name} is too large ({sizes[name]} bytes; the limit is "
                f"{self._max_manifest_bytes})."
            )
        content = archive.read(name, limit=self._max_manifest_bytes)
        try:
            manifest = json.loads(
                content,
                object_pairs_hook=_object_without_repeated_keys,
                parse_constant=_refuse_constant,
                parse_float=_finite_float,
            )
        except _RepeatedKey as error:
            # `json.loads` alone keeps the last of two equal keys, so two readers could see
            # two different manifests in one file.
            raise BundleError(f"{name} repeats the key {quoted(str(error))}.") from None
        except (ValueError, RecursionError):
            raise BundleError(f"{name} is not valid JSON.") from None
        if not isinstance(manifest, dict):
            raise BundleError(f"{name} is not a JSON object.")
        return manifest

    def _check_header(self, raw: dict[str, Any], target: ServiceAccount) -> _Header:
        """Takes: the parsed manifest and the target account. Returns: the checked header (all
        but the documents). Raises `BundleError` for an unknown format, a bad header, another
        account or another release, in that order."""
        version = raw.get(BundleManifestKey.FORMAT_VERSION)
        # `type(...) is int`: JSON `true` is a Python `bool`, which is equal to 1.
        if type(version) is not int or version != BUNDLE_FORMAT_VERSION:
            raise BundleError(
                f"The export zip is in format version {printable_repr(version)}; this import reads only "
                f"version {BUNDLE_FORMAT_VERSION}."
            )
        serializer = ImportBundleHeaderSerializer(data=raw)
        if not serializer.is_valid():
            raise BundleError(self._describe(serializer.errors))
        header: dict[str, Any] = serializer.validated_data
        self._check_account(header[BundleManifestKey.SERVICE_ACCOUNT], target)
        versions = header[BundleManifestKey.VERSIONS]
        made_by = versions[VersionKey.PIPELINE]
        if made_by != self._pipeline_version:
            raise BundleError(
                f"The export zip was made by release {quoted(made_by)}, but this is release "
                f"{self._pipeline_version!r}. Results from one release are never mixed with "
                "another's: run the import from the release that made it."
            )
        return _Header(
            exported_at=header[BundleManifestKey.EXPORTED_AT],
            versions=BundleVersions(
                pipeline=made_by,
                opendataloader_pdf=versions[VersionKey.OPENDATALOADER_PDF],
                verapdf=versions[VersionKey.VERAPDF],
            ),
            unfinished_documents_skipped=header[BundleManifestKey.UNFINISHED_SKIPPED],
        )

    @staticmethod
    def _check_account(claimed: dict[str, Any], target: ServiceAccount) -> None:
        """Takes: the account block of the manifest and the target. Raises `BundleError` unless
        id, name and organization all match: an id alone can belong to a different account in
        another database (ADR 0047)."""
        found = (claimed[AccountKey.ID], claimed[AccountKey.NAME], claimed[AccountKey.ORGANIZATION])
        wanted = (target.id, target.name, target.organization.name)
        if found != wanted:
            raise BundleError(
                f"The export zip is for service account {found[0]} ({quoted(found[1])}, "
                f"organization {quoted(found[2])}), but it is being loaded into service "
                f"account {wanted[0]} ({wanted[1]!r}, organization {wanted[2]!r})."
            )

    def _read_documents(self, raw: dict[str, Any], bundle_release: str) -> list[ImportedResult]:
        """Takes: the parsed manifest and the release its header names. Returns: every document,
        checked. Raises `BundleError` if one is invalid, from another release, or listed twice."""
        serializer = ImportBundleSerializer(data=raw, context={NOW_CONTEXT_KEY: self._now()})
        if not serializer.is_valid():
            raise BundleError(self._describe(serializer.errors))
        entries = serializer.validated_data[BundleManifestKey.REMEDIATIONS]
        if not entries:
            raise BundleError("The export zip lists no documents.")
        results = [self._to_result(entry) for entry in entries]
        for result in results:
            if result.remediation.pipeline_version != bundle_release:
                raise BundleError(
                    f"Document {result.remediation.id} ran under pipeline version "
                    f"{quoted(result.remediation.pipeline_version)}, not the export zip's "
                    f"{quoted(bundle_release)}."
                )
        self._refuse_repeats(
            [result.remediation.id for result in results], "Two documents have the same id"
        )
        self._refuse_repeats(
            [result.remediation.content_hash for result in results],
            "Two documents are the same file (the same content hash)",
        )
        return results

    @staticmethod
    def _describe(errors: Any) -> str:
        """Takes: a serializer's `errors`. Returns: the message for a manifest that is not valid."""
        return describe_problems(errors, f"{BundleMember.MANIFEST} is not valid:")

    @staticmethod
    def _refuse_repeats(values: list[Any], message: str) -> None:
        """Takes: values that must all differ, and what to say if two do not. Raises
        `BundleError` naming up to three repeated values."""
        repeated = [value for value, count in Counter(values).items() if count > 1]
        if repeated:
            raise BundleError(f"{message}: {', '.join(str(value) for value in repeated[:3])}.")

    @staticmethod
    def _to_result(entry: dict[str, Any]) -> ImportedResult:
        """Takes: one checked entry. Returns: it as an `ImportedResult`."""
        row = dict(entry)
        artifacts = [ImportedArtifact(**part) for part in row.pop(EntryKey.ARTIFACTS)]
        verification_results = [
            ImportedVerificationResult(**part) for part in row.pop(EntryKey.VERIFICATION_RESULTS)
        ]
        score = row.pop(EntryKey.SCORE)
        files = row.pop(EntryKey.FILES)
        return ImportedResult(
            remediation=ImportedRemediation(**row),
            artifacts=artifacts,
            verification_results=verification_results,
            score=ImportedScore(**score) if score is not None else None,
            files={
                role: BundleFile(**files[role]) if files[role] is not None else None
                for role in FileRole
            },
        )

    @staticmethod
    def _check_members(sizes: dict[str, int], results: list[ImportedResult]) -> None:
        """Takes: the zip's members with their sizes, and the documents. Raises `BundleError`
        unless the zip holds exactly `manifest.json` and the PDFs the manifest lists, each of
        the size the manifest gives. (Each listed path is already the fixed name for its
        document; see `ImportRemediationSerializer.validate`.)"""
        expected = {BundleMember.MANIFEST.value: sizes[BundleMember.MANIFEST.value]}
        for result in results:
            for file in result.files.values():
                if file is not None:
                    expected[file.path] = file.size
        missing = [name for name in expected if name not in sizes]
        if missing:
            raise BundleError(
                f"The export zip is missing {len(missing)} file(s) the manifest lists, such as "
                f"{quoted(missing[0])}."
            )
        extra = [name for name in sizes if name not in expected]
        if extra:
            raise BundleError(
                f"The export zip holds {len(extra)} file(s) that are not listed in the manifest, "
                f"such as {quoted(extra[0])}."
            )
        for name, size in expected.items():
            if sizes[name] != size:
                raise BundleError(
                    f"The size of {quoted(name)} in the zip ({sizes[name]} bytes) is not the "
                    f"size the manifest gives ({size})."
                )

    @staticmethod
    def _check_pdfs(archive: ZipReader, results: list[ImportedResult]) -> None:
        """Takes: the open zip and the documents. Reads every PDF once, in chunks, and raises
        `BundleError` unless its SHA-256 is the manifest's, and an original's is also the
        document's own `content_hash`."""
        for result in results:
            for role, file in result.files.items():
                if file is None:
                    continue
                hasher = ChunkHasher()
                for chunk in archive.chunks(file.path, expected_size=file.size):
                    hasher.update(chunk)
                if hasher.sha256 != file.sha256:
                    raise BundleError(
                        f"The {role.value} PDF of document {result.remediation.id} does not "
                        "match the SHA-256 the manifest gives."
                    )
                if role is FileRole.ORIGINAL and hasher.sha256 != result.remediation.content_hash:
                    raise BundleError(
                        f"The original PDF of document {result.remediation.id} does not match "
                        "the document's own content hash."
                    )


class _RepeatedKey(ValueError):
    """A JSON object holds the same key twice."""


def _object_without_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Takes: the key-value pairs of one JSON object, in order. Returns: them as a dict, or
    raises `_RepeatedKey` naming the key if one appears twice."""
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise _RepeatedKey(key)
        seen[key] = value
    return seen


def _refuse_constant(constant: str) -> float:
    """Takes: `NaN`, `Infinity` or `-Infinity`, which Python's JSON reader accepts but JSON does
    not allow, and which Postgres cannot store in a JSON column. Raises `ValueError`, so the
    manifest is reported as not valid JSON."""
    raise ValueError(constant)


def _finite_float(text: str) -> float:
    """Takes: the text of a JSON number with a fraction or exponent. Returns: it as a float.
    Raises `ValueError` if it is too big for one (`1e999` reads as infinity, which Postgres cannot
    store in a JSON column), so the manifest is reported as not valid JSON."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value

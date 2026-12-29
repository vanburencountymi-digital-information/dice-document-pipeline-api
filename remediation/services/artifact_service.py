import logging
import os
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager

from django.conf import settings
from django.core.files.base import File
from django.core.files.storage import default_storage

from common.db import retry_on_lost_connection
from common.error_logging.client import ErrorLoggingClient
from common.error_logging.constants import ErrorLoggingTag
from remediation.adapters.alt_text.claude_vision import ClaudeVisionClient
from remediation.adapters.alt_text.pike_pdf import (
    PikePdfAdapter as AltTextPikePdfAdapter,
)
from remediation.adapters.base import (
    AltText,
    AltTextAdapter,
    ContentCheckAdapter,
    FigureCandidate,
    FontRepairAdapter,
    LinkAdapter,
    MetadataAdapter,
    NoDescriptionError,
    OCRAdapter,
    PageOrientationAdapter,
)
from remediation.adapters.content_check.pike_pdf import (
    PikePdfAdapter as ContentCheckPikePdfAdapter,
)
from remediation.adapters.font_repair.pike_pdf import (
    PikePdfAdapter as FontRepairPikePdfAdapter,
)
from remediation.adapters.link.pike_pdf import PikePdfAdapter as LinkPikePdfAdapter
from remediation.adapters.metadata.pike_pdf import PikePdfAdapter
from remediation.adapters.ocr.open_data_loader import OpenDataLoaderAdapter
from remediation.adapters.page_orientation.tesseract import TesseractAdapter
from remediation.build_storage_paths import build_step_output_dir
from remediation.models import (
    Remediation,
    RemediationArtifact,
    RemediationContentCheck,
)
from remediation.services.cached_alt_text_service import CachedAltTextService

LOGGER = logging.getLogger(__name__)


class ArtifactService:
    """Mixin for pipeline step services that records their outcome as a `RemediationArtifact`.

    Subclasses set `step` to the `RemediationArtifact.Step` they represent. Every step is
    gated by a `RUN_<STEP>` setting named after the step itself (default off), so gating a
    new step never needs its own registration — just add the setting.
    """

    step: RemediationArtifact.Step

    def __init__(self, error_logging: ErrorLoggingClient | None = None) -> None:
        self.error_logging = error_logging or ErrorLoggingClient()

    @property
    def setting_name(self) -> str:
        return f"RUN_{self.step.name}"

    def is_disabled(self) -> bool:
        return not getattr(settings, self.setting_name)

    def record_skip(self, remediation: Remediation) -> RemediationArtifact:
        return self.mark_skipped(remediation, f"{self.setting_name} is disabled")

    def report_exception(self, exc: Exception, remediation: Remediation) -> None:
        self.error_logging.report_exception(
            exc,
            tags={
                ErrorLoggingTag.STEP: self.step.value,
                ErrorLoggingTag.REMEDIATION_ID: str(remediation.id),
            },
        )

    def record_failure(self, remediation: Remediation, exc: Exception) -> None:
        """Logs and reports what stopped this step, and marks it failed. Call from the
        `except` block that caught `exc`, so the log gets its traceback.

        Takes: the attempt and the exception that stopped this step.
        """
        LOGGER.exception("remediation %s: %s failed", remediation.id, self.step)
        self.report_exception(exc, remediation)
        self.mark_failed(remediation, str(exc))

    def construct_output_dir(self, remediation: Remediation) -> str:
        """This step's own storage-key prefix for one remediation attempt (ADR 0008):
        `remediations/<service_account_id>/<content_hash>/<remediation_id>/<step>/`.

        Pure string construction, not a real filesystem directory — `default_storage`
        isn't guaranteed to have one (`S3Storage.path()` raises `NotImplementedError`).
        Combine with a filename and pass to `persist_output` as the destination URI.
        """
        return build_step_output_dir(
            remediation.service_account_id,
            remediation.content_hash,
            remediation.id,
            self.step.value,
        )

    @contextmanager
    def local_input_copy(self, pdf_uri: str) -> Iterator[str]:
        """Copies `pdf_uri` out of `default_storage` into a real local file, since local
        tools (veraPDF, pikepdf, PyMuPDF, OpenDataLoader) need an actual filesystem path,
        not a storage-abstracted name. `.open()` is a standard `Storage` API method every
        backend implements, unlike `.path()`. Cleans up the temp file on exit either way.
        """
        with tempfile.TemporaryDirectory() as tmp_dir:
            local_path = os.path.join(tmp_dir, os.path.basename(pdf_uri))
            with default_storage.open(pdf_uri, "rb") as remote_file, open(local_path, "wb") as f:
                f.write(remote_file.read())
            yield local_path

    def persist_output(self, local_path: str, dest_uri: str) -> str:
        """Uploads a local tool's output file to `default_storage` at `dest_uri` — the
        write-side counterpart to `local_input_copy`. Returns the actual name saved to.

        Deletes any existing object at `dest_uri` first: ADR 0008's paths are deterministic
        on purpose (the same remediation + step always lands at the same key). Retries create
        new remediation rows, so this only happens when a redelivered task re-runs a step that
        didn't complete the first time (ADR 0019).
        """
        if default_storage.exists(dest_uri):
            default_storage.delete(dest_uri)
        with open(local_path, "rb") as fh:
            return default_storage.save(dest_uri, File(fh))

    def completed_output_uri(self, remediation: Remediation) -> str | None:
        """This step's `output_uri` if it already completed for `remediation`, else `None`
        (ADR 0019). Steps check this first so a redelivered task never re-runs finished work.
        Only `COMPLETED` counts — a `FAILED` or `SKIPPED` step is allowed to run again.
        """
        return (
            remediation.artifacts.filter(
                step=self.step, status=RemediationArtifact.StepStatus.COMPLETED
            )
            .values_list("output_uri", flat=True)
            .first()
        )

    def run(self, remediation: Remediation, *, pdf_uri: str) -> str:
        """Runs this step, unless it already completed for `remediation` (ADR 0019) — then
        `resume_completed` stands in for it, so a redelivered task never redoes finished work.
        Subclasses put their actual work in `_run`, or, if they rewrite the PDF, in
        `TransformService.transform`.
        """
        existing_output_uri = self.completed_output_uri(remediation)
        if existing_output_uri is not None:
            return self.resume_completed(remediation, existing_output_uri)
        return self._run(remediation, pdf_uri=pdf_uri)

    def resume_completed(self, remediation: Remediation, output_uri: str) -> str:
        """What `run` returns for an already-completed step. Default: the step's previous
        output. `VerificationService` overrides this to replay its stored verdict.
        """
        return output_uri

    def _run(self, remediation: Remediation, *, pdf_uri: str) -> str:
        raise NotImplementedError

    @retry_on_lost_connection
    def _mark_status(
        self, remediation: Remediation, status: RemediationArtifact.StepStatus, **fields: str
    ) -> RemediationArtifact:
        # Upsert, not create (ADR 0019): a redelivered task re-running a previously failed
        # step overwrites its row instead of tripping `one_artifact_per_step`. Blank defaults
        # so a stale `error` doesn't survive a later success (and vice versa).
        artifact, _ = RemediationArtifact.objects.update_or_create(
            remediation=remediation,
            step=self.step,
            defaults={"status": status, "output_uri": "", "error": "", **fields},
        )
        return artifact

    def mark_completed(self, remediation: Remediation, output_uri: str) -> RemediationArtifact:
        return self._mark_status(
            remediation, RemediationArtifact.StepStatus.COMPLETED, output_uri=output_uri
        )

    def mark_skipped(self, remediation: Remediation, reason: str) -> RemediationArtifact:
        return self._mark_status(remediation, RemediationArtifact.StepStatus.SKIPPED, error=reason)

    def mark_failed(self, remediation: Remediation, error: str) -> RemediationArtifact:
        return self._mark_status(remediation, RemediationArtifact.StepStatus.FAILED, error=error)


class TransformService(ArtifactService, ABC):
    """A step that rewrites the PDF. Subclasses set `step` and do the rewrite in `transform`;
    copying the file in, saving the result and recording the outcome happen here.

    A failed rewrite never stops the pipeline: the input is handed on to the next step.
    """

    @abstractmethod
    def transform(self, remediation: Remediation, pdf_path: str, *, output_dir: str) -> str | None:
        """Takes: the attempt, a local copy of the PDF and a folder to write into.
        Returns: the new file's path, or None if there was nothing to change.
        """

    def _run(self, remediation: Remediation, *, pdf_uri: str) -> str:
        try:
            with (
                self.local_input_copy(pdf_uri) as pdf_path,
                tempfile.TemporaryDirectory() as local_output_dir,
            ):
                output_path = self.transform(remediation, pdf_path, output_dir=local_output_dir)
                if output_path is None:
                    output_uri = pdf_uri
                else:
                    dest_uri = (
                        f"{self.construct_output_dir(remediation)}{os.path.basename(output_path)}"
                    )
                    output_uri = self.persist_output(output_path, dest_uri)
        except Exception as exc:
            self.record_failure(remediation, exc)
            return pdf_uri

        self.mark_completed(remediation, output_uri=output_uri)
        return output_uri


class PageOrientationService(TransformService):
    """Turns sideways and upside-down scans upright before OCR reads them (ADR 0052)."""

    step = RemediationArtifact.Step.PAGE_ORIENTATION

    def __init__(
        self,
        adapter: PageOrientationAdapter | None = None,
        error_logging: ErrorLoggingClient | None = None,
    ) -> None:
        super().__init__(error_logging)
        self.adapter = adapter or TesseractAdapter()

    def transform(self, remediation: Remediation, pdf_path: str, *, output_dir: str) -> str | None:
        result = self.adapter.turn_upright(pdf_path, output_dir=output_dir)
        if result is None:
            return None
        LOGGER.info("remediation %s: turned pages %s upright", remediation.id, result.page_numbers)
        return result.output_path


class OCRService(TransformService):
    """OCR + tagging in one call (ADR 0045). Produces the tagged PDF directly."""

    step = RemediationArtifact.Step.OCR

    def __init__(
        self,
        adapter: OCRAdapter | None = None,
        error_logging: ErrorLoggingClient | None = None,
    ) -> None:
        super().__init__(error_logging)
        self.adapter = adapter or OpenDataLoaderAdapter(
            hybrid_url=settings.OPENDATALOADER_HYBRID_URL
        )

    def transform(self, remediation: Remediation, pdf_path: str, *, output_dir: str) -> str:
        return self.adapter.extract(pdf_path, output_dir=output_dir)


class FontRepairService(TransformService):
    """Recovers missing `/ToUnicode` mappings on embedded fonts whose character codes are
    shifted from true Unicode by a constant, per-font offset — see the font-repair plan for the
    full root-cause writeup. Doesn't touch tag structure or metadata; purely a font-dictionary
    repair, same footprint as `LinkService`.
    """

    step = RemediationArtifact.Step.FONT_REPAIR

    def __init__(
        self,
        adapter: FontRepairAdapter | None = None,
        error_logging: ErrorLoggingClient | None = None,
    ) -> None:
        super().__init__(error_logging)
        self.adapter = adapter or FontRepairPikePdfAdapter()

    def transform(self, remediation: Remediation, pdf_path: str, *, output_dir: str) -> str:
        return self.adapter.repair(pdf_path, output_dir=output_dir)


DEFAULT_TITLE = "Untitled document"


def _derive_title(remediation: Remediation) -> str:
    """Used by `MetadataService` for dc:title.

    original_filename is blank on old rows predating that field, and callers can still
    pass "" — fall back rather than deriving an empty title.
    """
    stem = os.path.splitext(remediation.original_filename)[0]
    return stem or DEFAULT_TITLE


class MetadataService(TransformService):
    """Normalizes accessibility metadata OpenDataLoader's tagging leaves incomplete —
    `MarkInfo`/`Lang`/title/tab-order (ADR 0003 stage 3), via pikepdf. Doesn't touch tag
    structure; see ADR 0010 for why this step is `finalize_metadata`, not `finalize_tags`.
    """

    step = RemediationArtifact.Step.FINALIZE_METADATA

    def __init__(
        self,
        adapter: MetadataAdapter | None = None,
        error_logging: ErrorLoggingClient | None = None,
    ) -> None:
        super().__init__(error_logging)
        self.adapter = adapter or PikePdfAdapter()

    def transform(self, remediation: Remediation, pdf_path: str, *, output_dir: str) -> str:
        return self.adapter.finalize(
            pdf_path,
            output_dir=output_dir,
            title=_derive_title(remediation),
            lang=settings.LANGUAGE_CODE,
        )


class LinkService(TransformService):
    """Gives every untagged `/Link` annotation a struct-tree presence (ADR 0003 stage 5,
    "Repair links"), via pikepdf. No title/lang derivation — this step only touches
    annotation/struct-tree wiring, not document metadata.
    """

    step = RemediationArtifact.Step.LINK_TAG

    def __init__(
        self,
        adapter: LinkAdapter | None = None,
        error_logging: ErrorLoggingClient | None = None,
    ) -> None:
        super().__init__(error_logging)
        self.adapter = adapter or LinkPikePdfAdapter()

    def transform(self, remediation: Remediation, pdf_path: str, *, output_dir: str) -> str:
        return self.adapter.repair(pdf_path, output_dir=output_dir)


class AltTextService(TransformService):
    """Generates WCAG-standard `/Alt` descriptions for untagged `<Figure>`
    elements via Claude Vision (ADR 0003 stage 6, "Enrich figures"; ADR 0005). Splits PDF-
    side work (`AltTextAdapter`) from the descriptions (`CachedAltTextService`) rather than one
    class doing both — this is the only stage that needs both an outside-package and an
    outside-API integration.
    """

    step = RemediationArtifact.Step.ALT_TEXT
    # Bounds what one document can cost: each distinct image may be a paid call. Saved
    # ones count too.
    MAX_DISTINCT_IMAGES = 500

    def __init__(
        self,
        adapter: AltTextAdapter | None = None,
        cache_service: CachedAltTextService | None = None,
        error_logging: ErrorLoggingClient | None = None,
    ) -> None:
        super().__init__(error_logging)
        self.adapter = adapter or AltTextPikePdfAdapter()
        self.cache_service = cache_service or CachedAltTextService(
            ClaudeVisionClient(
                api_key=settings.ANTHROPIC_API_KEY, model=settings.CLAUDE_VISION_MODEL
            )
        )

    def transform(self, remediation: Remediation, pdf_path: str, *, output_dir: str) -> str:
        alt_by_ref: dict[tuple[int, int], AltText] = {}
        # One lookup or call per distinct image: a document can repeat the same bullet hundreds of
        # times. None records that there was no answer, so it isn't asked for again.
        answers: dict[bytes, AltText | None] = {}
        figures_over_limit = 0
        for candidate in self.adapter.collect_figures(pdf_path):
            if candidate.image_bytes not in answers:
                if len(answers) >= self.MAX_DISTINCT_IMAGES:
                    figures_over_limit += 1
                    continue
                answers[candidate.image_bytes] = self._describe(remediation, candidate)
            answer = answers[candidate.image_bytes]
            # "Decorative" about a whole page says nothing about the one figure on it.
            if answer is not None and not (candidate.is_page_render and answer.is_decorative):
                alt_by_ref[candidate.ref] = answer
        if figures_over_limit:
            LOGGER.warning(
                "remediation %s: %s figures left without alt text, over the limit of %s images",
                remediation.id,
                figures_over_limit,
                self.MAX_DISTINCT_IMAGES,
            )
        return self.adapter.write_alt_text(pdf_path, output_dir=output_dir, alt_by_ref=alt_by_ref)

    def _describe(self, remediation: Remediation, candidate: FigureCandidate) -> AltText | None:
        """Takes: the remediation and a figure. Returns: the saved
        or newly asked alt text, or None if there is no complete one, which is reported.
        """
        try:
            return self.cache_service.describe(remediation, candidate)
        except NoDescriptionError as exc:
            # One incomplete reply must not throw away the other figures' descriptions.
            LOGGER.warning(
                "remediation %s: no description for a figure on page %s: %s",
                remediation.id,
                candidate.page_number,
                exc,
            )
            self.report_exception(exc, remediation)
            return None


class ContentCheckService(ArtifactService):
    """Lists content problems for a person to review. Advisory only, never a compliance
    determination, so it never blocks the pipeline.
    """

    step = RemediationArtifact.Step.CONTENT_CHECK

    def __init__(
        self,
        adapter: ContentCheckAdapter | None = None,
        error_logging: ErrorLoggingClient | None = None,
    ) -> None:
        super().__init__(error_logging)
        self.adapter = adapter or ContentCheckPikePdfAdapter()

    def _run(self, remediation: Remediation, *, pdf_uri: str) -> str:
        try:
            with self.local_input_copy(pdf_uri) as pdf_path:
                manual_review_items = self.adapter.check(pdf_path)
        except Exception as exc:
            # A list an earlier delivery saved is not about this run.
            RemediationContentCheck.objects.filter(remediation=remediation).delete()
            self.record_failure(remediation, exc)
            return pdf_uri

        # A redelivered step may find the row already saved (ADR 0019).
        RemediationContentCheck.objects.update_or_create(
            remediation=remediation,
            defaults={"manual_review_items": manual_review_items},
        )
        self.mark_completed(remediation, output_uri=pdf_uri)
        return pdf_uri

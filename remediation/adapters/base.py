"""Base Adapters for processes; put framework-specific adapters in /adapters/ instead."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal, NoReturn

from remediation.verification_types import FailedRule

# The only image formats Claude Vision (and the wider `anthropic` SDK) accepts.
ImageMediaType = Literal["image/jpeg", "image/png", "image/gif", "image/webp"]


class AdapterError(Exception):
    """Base error class - step is clear from the pipeline itself."""


class NoDescriptionError(AdapterError):
    """The vision API answered, but with no complete description. Only that figure is
    affected."""


class Adapter(ABC):
    """Base class for adapters (package) and clients (outside APIs)"""

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    def raise_adapter_error(self, message: str) -> NoReturn:
        raise AdapterError(message)


@dataclass(frozen=True)
class VerificationOutcome:
    """Result of one `VerificationAdapter.validate()` call. A dataclass rather than a tuple
    now that there are three fields to return.

    `verapdf_version` comes straight from the tool's own report (`buildInformation/
    releaseDetails[@id='core']`), not hardcoded — so a `VerificationResult` row always
    records what actually ran, independent of `severity.BUILT_AGAINST_VERAPDF_VERSION`
    (which is the version the severity *table* was last reviewed against).
    """

    is_compliant: bool
    failed_rules: list[FailedRule]
    verapdf_version: str


class VerificationAdapter(Adapter):
    """Base class that wraps adapters for precheck and postcheck stages"""

    @abstractmethod
    def validate(self, pdf_path: str) -> VerificationOutcome:
        pass


@dataclass(frozen=True)
class TurnResult:
    """What `PageOrientationAdapter.turn_upright` changed: the new file, and which pages
    (counting from 1) were turned.
    """

    output_path: str
    page_numbers: list[int]


class PageOrientationAdapter(Adapter):
    """Base class that wraps adapters for the page_orientation stage."""

    @abstractmethod
    def turn_upright(self, pdf_path: str, *, output_dir: str) -> TurnResult | None:
        """Takes: a PDF and a folder to write into. Returns: the new file and the pages turned,
        or None if no page needed turning.
        """


class OCRAdapter(Adapter):
    """Base class that wraps adapters for the OCR/tagging stage."""

    @abstractmethod
    def extract(self, pdf_path: str, *, output_dir: str) -> str:
        pass


class MetadataAdapter(Adapter):
    """Base class that wraps adapters for the finalize_metadata stage."""

    @abstractmethod
    def finalize(self, pdf_path: str, *, output_dir: str, title: str, lang: str) -> str:
        pass


class LinkAdapter(Adapter):
    """Base class that wraps adapters for the link_tag stage."""

    @abstractmethod
    def repair(self, pdf_path: str, *, output_dir: str) -> str:
        pass


class FontRepairAdapter(Adapter):
    """Base class that wraps adapters for the font_repair stage."""

    @abstractmethod
    def repair(self, pdf_path: str, *, output_dir: str) -> str:
        pass


@dataclass(frozen=True)
class FigureCandidate:
    """One `<Figure>` element needing alt text, plus the image data to describe it with.

    `ref` is `(page_idx, fig_n)` rather than a live pikepdf object handle, since object
    handles don't survive across separate `pikepdf.open()` calls — `AltTextAdapter`
    implementations re-derive the same struct-tree walk to relocate an element by `ref`
    when writing results back.
    """

    ref: tuple[int, int]
    page_number: int
    image_bytes: bytes
    media_type: ImageMediaType
    # The image is the whole page, because the figure's own couldn't be had.
    is_page_render: bool = False


@dataclass(frozen=True)
class AltText:
    """What to tell a screen reader about an image: a description, or that it is decorative
    and should be skipped. Always one of the two, so that nothing missing or gone wrong can
    pass for "decorative".
    """

    text: str = ""
    is_decorative: bool = False

    def __post_init__(self) -> None:
        if bool(self.text.strip()) == self.is_decorative:
            raise ValueError("alt text needs a description or to be marked decorative")


class AltTextAdapter(Adapter):
    """Base class that wraps adapters for the alt_text stage's PDF-side work (struct-tree
    reading and writing). Pairs with `AltTextClient` for the vision-API call itself —
    this stage needs both an outside-package integration and an outside-API integration,
    unlike every other stage, which only needs one.
    """

    @abstractmethod
    def collect_figures(self, pdf_path: str) -> list[FigureCandidate]:
        pass

    @abstractmethod
    def write_alt_text(
        self, pdf_path: str, *, output_dir: str, alt_by_ref: dict[tuple[int, int], AltText]
    ) -> str:
        """Takes: a PDF, a folder and each figure's alt text. A description is written to the
        figure, a decorative one is hidden from screen readers where that is safe (ADR 0053),
        and a figure with no entry is left as it was. Returns: the path of the new PDF.
        """


class AltTextClient(Adapter):
    """Base class that wraps clients for the alt_text stage's vision-API call."""

    @property
    @abstractmethod
    def version(self) -> str:
        """Returns: a short string naming what produces the alt text. It changes whenever the
        same image could get a different kind of answer.
        """

    @abstractmethod
    def describe(
        self,
        image_bytes: bytes,
        *,
        media_type: ImageMediaType,
    ) -> AltText:
        """Takes: the image and its media type.
        Returns: complete alt text. Raises `NoDescriptionError` if the
        reply is unfinished or states no usable alt text, and `AdapterError` if the call fails.
        """


class ContentCheckAdapter(Adapter):
    """Base class for the optional, non-blocking content check stage. Implementations must
    never let a failure propagate past `ContentCheckService.run` — see services/artifact_service.py.
    """

    @abstractmethod
    def check(self, pdf_path: str) -> list[str]:
        """Takes: a PDF. Returns: the items a person should review."""

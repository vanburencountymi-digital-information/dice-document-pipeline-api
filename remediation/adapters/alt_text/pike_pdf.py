import logging
import os
import re
from collections import defaultdict
from dataclasses import dataclass

import pikepdf
import pymupdf as fitz

from remediation.adapters.base import AltTextAdapter, FigureCandidate, ImageMediaType
from remediation.marked_content import marked_content_properties, struct_kids

LOGGER = logging.getLogger(__name__)

# OpenDataLoader stamps `/Alt = "image " + counter` on every untagged `<Figure>` it
# produces (AutoTaggingProcessor.java's `setStringEntry`/`IMAGE_REPLACEMENT_TEXT`) — a
# PDF/UA-compliance placeholder, not a real description (its own source comment calls
# it "a known false alternative for AT users"). Without this exclusion, every figure
# reaching this stage would already look "described" and get silently skipped.
_PLACEHOLDER_ALT_PATTERN = re.compile(r"^image \d+$")

# PyMuPDF's `extract_image()` "ext" -> the media type Claude Vision actually accepts.
# An embedded format outside this set (e.g. jpx, tiff) is converted to JPEG, or the page is
# rendered if the image is too large to convert.
_SUPPORTED_MEDIA_TYPES: dict[str, ImageMediaType] = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
}


@dataclass(frozen=True)
class _EmbeddedImage:
    xref: int
    width: int
    height: int


class PikePdfAdapter(AltTextAdapter):
    """Wraps pikepdf + PyMuPDF to collect and write back alt text for `<Figure>` struct
    elements (ADR 0003 stage 6, "Enrich figures"). Deliberately never uses a figure's
    derived bounding box to crop anything — see the docling bug-list memory for why that's
    unreliable. Instead: the figure's marked content (`/MCID`) says which image XObject it
    draws, and that embedded image is extracted directly; if it doesn't draw exactly one
    image, the whole page is rendered instead. See ADR 0005.
    """

    MAX_STRUCT_TREE_DEPTH = 30
    # Images with a smaller area are treated as decorative: no Claude call.
    MIN_DECORATIVE_AREA_PX = 60 * 60
    # Claude scales larger images down anyway, so converting them any bigger only adds bytes.
    MAX_CONVERTED_SIDE_PX = 1568
    # Images declaring a larger area than this aren't converted (a 600 dpi letter page is
    # about 34M px). Not a memory guarantee: the page render still decodes them.
    MAX_CONVERTED_SOURCE_AREA_PX = 40_000_000

    @property
    def name(self) -> str:
        return "pikepdf Adapter"

    def collect_figures(self, pdf_path: str) -> list[FigureCandidate]:
        """Returns one `FigureCandidate` per `<Figure>` struct element missing `/Alt`, in
        struct-tree traversal order per page — the same order `write_alt_text` re-derives,
        so `FigureCandidate.ref` stays valid across the two separate `pikepdf.open()` calls.
        """
        try:
            with pikepdf.open(pdf_path) as pdf:
                figures_by_page = self._walk_figures(pdf)
                images_by_page = {
                    page_idx: self._image_for_each_figure(pdf.pages[page_idx], page_figs)
                    for page_idx, page_figs in figures_by_page.items()
                }
        except Exception as exc:
            self.raise_adapter_error(f"pikepdf failed to collect figures: {exc}")

        if not images_by_page:
            return []

        candidates: list[FigureCandidate] = []
        try:
            with fitz.open(pdf_path) as doc:
                for page_idx in sorted(images_by_page):
                    page = doc[page_idx]

                    for fig_n, image in enumerate(images_by_page[page_idx]):
                        image_bytes, media_type, decorative = self._extract_candidate_image(
                            doc, page, image
                        )
                        candidates.append(
                            FigureCandidate(
                                ref=(page_idx, fig_n),
                                page_number=page_idx + 1,
                                image_bytes=image_bytes,
                                media_type=media_type,
                                decorative=decorative,
                            )
                        )
        except Exception as exc:
            self.raise_adapter_error(f"PyMuPDF failed to extract figure images: {exc}")

        return candidates

    def write_alt_text(
        self, pdf_path: str, *, output_dir: str, alt_by_ref: dict[tuple[int, int], str]
    ) -> str:
        """Writes `alt_by_ref`'s strings back to their matching `<Figure>` elements (re-
        walked fresh, same as `collect_figures`) and saves into `output_dir` under the same
        filename. Same as v1: a falsy alt (decorative, empty string) leaves `/Alt` unset
        rather than writing an empty string.
        """
        os.makedirs(output_dir, exist_ok=True)
        output_path = os.path.join(output_dir, os.path.basename(pdf_path))

        try:
            with pikepdf.open(pdf_path) as pdf:
                figures_by_page = self._walk_figures(pdf)
                for page_idx, page_figs in figures_by_page.items():
                    for fig_n, elem in enumerate(page_figs):
                        alt = alt_by_ref.get((page_idx, fig_n))
                        if alt:
                            elem["/Alt"] = pikepdf.String(alt)
                pdf.save(output_path)
        except Exception as exc:
            self.raise_adapter_error(f"pikepdf failed to write alt text: {exc}")

        return output_path

    def _image_for_each_figure(
        self, page: pikepdf.Page, figures: list[pikepdf.Object]
    ) -> list[_EmbeddedImage | None]:
        """Finds the one image each figure's marked content draws.

        Takes: a page and the figures on it. Returns: one entry per figure, `None` if it
        draws no image or several, or the page's content can't be read.
        """
        try:
            drawn = self._xobjects_by_mcid(page)
            return [self._only_image(figure, page, drawn) for figure in figures]
        except Exception:
            # Only this page falls back to a render; the rest of the document carries on.
            LOGGER.warning("could not read a page's content to match figures", exc_info=True)
            return [None] * len(figures)

    def _only_image(
        self,
        figure: pikepdf.Object,
        page: pikepdf.Page,
        drawn: dict[int, list[pikepdf.Object]],
    ) -> _EmbeddedImage | None:
        """Takes: a figure, its page and what each MCID on it draws. Returns: the figure's
        image, or `None` if it draws no image or several.
        """
        xobjects = [x for mcid in self._mcids(figure, page) for x in drawn.get(mcid, [])]
        if len(xobjects) != 1 or xobjects[0].get("/Subtype") != pikepdf.Name.Image:
            return None
        xobject = xobjects[0]
        return _EmbeddedImage(xobject.objgen[0], int(xobject.Width), int(xobject.Height))

    def _xobjects_by_mcid(self, page: pikepdf.Page) -> dict[int, list[pikepdf.Object]]:
        """Lists what each piece of the page's marked content draws.

        Takes: a page. Returns: MCID to the images and forms drawn in it, at most two of
        them, since a figure is only matched when there is exactly one.
        """
        resources = page.resources
        xobjects: pikepdf.Object | dict = resources.get("/XObject", {})
        drawn: dict[int, list[pikepdf.Object]] = defaultdict(list)
        # One entry per open marked-content sequence: the MCID its content belongs to,
        # which is its own or else the enclosing one.
        open_sequences: list[int | None] = []
        for instruction in pikepdf.parse_content_stream(page):
            operator = str(instruction.operator)
            current = open_sequences[-1] if open_sequences else None
            if operator in ("BDC", "BMC"):
                properties = marked_content_properties(instruction.operands, resources)
                if properties is not None and "/MCID" in properties:
                    current = int(properties["/MCID"])
                open_sequences.append(current)
            elif operator == "EMC" and open_sequences:
                open_sequences.pop()
            elif operator == "Do" and current is not None and len(drawn[current]) < 2:
                name = str(instruction.operands[0])
                if name in xobjects:
                    drawn[current].append(xobjects[name])
        return drawn

    def _mcids(self, element: pikepdf.Object, page: pikepdf.Page, *, depth: int = 0) -> list[int]:
        """Finds the marked content that belongs to a struct element or its children.

        Takes: a struct element and its page. Returns: the MCIDs on that page.
        """
        if depth > self.MAX_STRUCT_TREE_DEPTH:
            return []
        mcids: list[int] = []
        for kid in struct_kids(element):
            if isinstance(kid, int):
                mcids.append(kid)
            elif isinstance(kid, pikepdf.Dictionary):
                kid_page = kid.get("/Pg")
                # `/Stm` means the MCID counts within a form's content, not the page's.
                if "/Stm" in kid or (kid_page is not None and kid_page.objgen != page.obj.objgen):
                    continue
                if "/MCID" in kid:
                    mcids.append(int(kid.MCID))
                else:
                    mcids.extend(self._mcids(kid, page, depth=depth + 1))
        return mcids

    def _extract_candidate_image(
        self, doc: fitz.Document, page: fitz.Page, image: _EmbeddedImage | None
    ) -> tuple[bytes, ImageMediaType, bool]:
        """Takes: the document, the page and the figure's image (None renders the page).
        Returns: the image bytes, their media type, and whether the figure is decorative.
        """
        if image is None:
            image_bytes, media_type = self._render_page(page)
            return image_bytes, media_type, False

        if image.width * image.height < self.MIN_DECORATIVE_AREA_PX:
            return b"", "image/png", True

        try:
            img_info = doc.extract_image(image.xref)
            resolved_media_type = _SUPPORTED_MEDIA_TYPES.get(img_info["ext"])
            if resolved_media_type is None:
                if image.width * image.height > self.MAX_CONVERTED_SOURCE_AREA_PX:
                    raise ValueError("image too large to convert")
                return self._convert_to_jpeg(doc, image.xref), "image/jpeg", False
            return img_info["image"], resolved_media_type, False
        except Exception:
            image_bytes, media_type = self._render_page(page)
            return image_bytes, media_type, False

    def _convert_to_jpeg(self, doc: fitz.Document, xref: int) -> bytes:
        """Takes: the document and an image's xref. Returns: the image as JPEG bytes."""
        # JPEG and Claude can't take every colour space (CMYK, say), so force RGB.
        pix = fitz.Pixmap(fitz.csRGB, fitz.Pixmap(doc, xref))
        scale = self.MAX_CONVERTED_SIDE_PX / max(pix.width, pix.height)
        if scale < 1:
            pix = fitz.Pixmap(pix, round(pix.width * scale), round(pix.height * scale))
        return pix.tobytes("jpg")

    def _render_page(self, page: fitz.Page, dpi: int = 120) -> tuple[bytes, ImageMediaType]:
        mat = fitz.Matrix(dpi / 72, dpi / 72)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        return pix.tobytes("png"), "image/png"

    def _walk_figures(self, pdf: pikepdf.Pdf) -> dict[int, list[pikepdf.Object]]:
        figures_by_page: dict[int, list[pikepdf.Object]] = defaultdict(list)
        if "/StructTreeRoot" not in pdf.Root:
            return figures_by_page

        page_map = self._build_page_map(pdf)
        self._collect_figure_elements(pdf, pdf.Root.StructTreeRoot, page_map, figures_by_page)
        return figures_by_page

    def _build_page_map(self, pdf: pikepdf.Pdf) -> dict[int, int]:
        return {page.obj.objgen[0]: i for i, page in enumerate(pdf.pages)}

    def _collect_figure_elements(
        self,
        pdf: pikepdf.Pdf,
        node: pikepdf.Object,
        page_map: dict[int, int],
        out: dict[int, list[pikepdf.Object]],
        *,
        depth: int = 0,
        inherited_page: pikepdf.Object | None = None,
    ) -> None:
        if depth > self.MAX_STRUCT_TREE_DEPTH or not isinstance(node, pikepdf.Dictionary):
            return

        pg_ref = node.get("/Pg", inherited_page)
        page_idx = None
        if isinstance(pg_ref, pikepdf.Dictionary):
            page_idx = page_map.get(pg_ref.objgen[0])

        if str(node.get("/S", "")) == "/Figure":
            alt_text = str(node.get("/Alt", "")).strip()
            needs_alt = not alt_text or bool(_PLACEHOLDER_ALT_PATTERN.fullmatch(alt_text))
            if needs_alt and page_idx is not None:
                out[page_idx].append(node)

        kids = node.get("/K")
        if kids is None:
            return
        items = list(kids) if isinstance(kids, pikepdf.Array) else [kids]
        for kid in items:
            if isinstance(kid, pikepdf.Dictionary):
                self._collect_figure_elements(
                    pdf, kid, page_map, out, depth=depth + 1, inherited_page=pg_ref
                )

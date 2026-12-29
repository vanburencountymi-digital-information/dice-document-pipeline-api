import io
import logging
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

import pikepdf
import pymupdf as fitz
from PIL import Image

from remediation.adapters.base import (
    AltText,
    AltTextAdapter,
    FigureCandidate,
    ImageMediaType,
)
from remediation.marked_content import (
    MAX_STRUCT_TREE_DEPTH,
    first_visit,
    kids_if_list_unwalked,
    marked_content_mcid,
    struct_kids,
)

LOGGER = logging.getLogger(__name__)

# OpenDataLoader stamps `/Alt = "image " + counter` on every untagged `<Figure>` it
# produces (AutoTaggingProcessor.java's `setStringEntry`/`IMAGE_REPLACEMENT_TEXT`) — a
# PDF/UA-compliance placeholder, not a real description (its own source comment calls
# it "a known false alternative for AT users"). Without this exclusion, every figure
# reaching this stage would already look "described" and get silently skipped.
_PLACEHOLDER_ALT_PATTERN = re.compile(r"^image \d+$")

# A figure is only turned into an artifact directly under one of these. Under a link, say,
# removing it would leave the link with nothing to read.
_ARTIFACT_SAFE_PARENTS = {"/Document", "/Part", "/Art", "/Sect", "/Div"}

# Operators that change drawing state or clip, but put nothing on the page.
_NON_PAINTING_OPERATORS = {
    "q",
    "Q",
    "cm",
    "gs",
    "w",
    "J",
    "j",
    "M",
    "d",
    "ri",
    "i",
    "g",
    "G",
    "rg",
    "RG",
    "k",
    "K",
    "cs",
    "CS",
    "sc",
    "SC",
    "scn",
    "SCN",
    "re",
    "W",
    "W*",
    "n",
}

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
                        image_bytes, media_type, is_page_render = self._extract_candidate_image(
                            doc, page, image
                        )
                        candidates.append(
                            FigureCandidate(
                                ref=(page_idx, fig_n),
                                page_number=page_idx + 1,
                                image_bytes=image_bytes,
                                media_type=media_type,
                                is_page_render=is_page_render,
                            )
                        )
        except Exception as exc:
            self.raise_adapter_error(f"PyMuPDF failed to extract figure images: {exc}")

        return candidates

    def write_alt_text(
        self, pdf_path: str, *, output_dir: str, alt_by_ref: dict[tuple[int, int], AltText]
    ) -> str:
        """Writes `alt_by_ref`'s descriptions to their matching `<Figure>` elements (re-
        walked fresh, same as `collect_figures`) and saves into `output_dir` under the same
        filename. A decorative entry turns the figure into an artifact, which screen readers
        skip, when that is safe to do; otherwise it stays tagged (ADR 0053). A figure with no
        entry is left as it was.

        Takes: the PDF, a folder and each figure's alt text. Returns: the path of the new PDF.
        """
        os.makedirs(output_dir, exist_ok=True)
        output_path = os.path.join(output_dir, os.path.basename(pdf_path))

        try:
            with pikepdf.open(pdf_path) as pdf:
                figures_by_page = self._walk_figures(pdf)
                references = None
                for page_idx, page_figs in figures_by_page.items():
                    decorative = []
                    for fig_n, elem in enumerate(page_figs):
                        alt = alt_by_ref.get((page_idx, fig_n))
                        if alt is None:
                            continue
                        if alt.is_decorative:
                            decorative.append(elem)
                        else:
                            elem["/Alt"] = pikepdf.String(alt.text)
                    if decorative:
                        if references is None:
                            references = self._mcid_references(pdf.Root.StructTreeRoot)
                        self._mark_as_artifacts(pdf, pdf.pages[page_idx], decorative, references)
                pdf.save(output_path)
        except Exception as exc:
            self.raise_adapter_error(f"pikepdf failed to write alt text: {exc}")

        return output_path

    def _mark_as_artifacts(
        self,
        pdf: pikepdf.Pdf,
        page: pikepdf.Page,
        figures: list[pikepdf.Object],
        references: Counter[tuple[tuple[int, int], int]],
    ) -> None:
        """Takes each figure out of the struct tree and marks what it draws as an artifact.
        A figure is left alone unless it plainly draws one image and nothing else.

        Takes: the PDF, a page of it, decorative figures on that page, and how many times
        the struct tree points at each (page, MCID).
        """
        try:
            instructions = list(pikepdf.parse_content_stream(page))
            sequences = self._image_only_sequences(instructions, page.resources)
            if "/StructParents" not in page.obj:
                return  # nothing records which element owns this page's content
            parent_tree = pikepdf.NumberTree(pdf.Root.StructTreeRoot.ParentTree)
            owners = parent_tree[int(page.obj.StructParents)]

            removed: dict[tuple[int, int], tuple[pikepdf.Object, set[tuple[int, int]]]] = {}
            for figure in figures:
                mcid = self._sole_mcid(figure, page)
                # Content a second element points at has to stay for that one.
                if mcid not in sequences or references[page.obj.objgen, mcid] != 1:
                    continue
                if not self._can_remove(figure, owners, mcid):
                    continue
                instructions[sequences[mcid]] = pikepdf.ContentStreamInstruction(
                    [pikepdf.Name.Artifact], pikepdf.Operator("BMC")
                )
                parent = figure.P
                removed.setdefault(parent.objgen, (parent, set()))[1].add(figure.objgen)
                owners[mcid] = None

            for parent, gone in removed.values():
                parent.K = pikepdf.Array(
                    [
                        kid
                        for kid in struct_kids(parent)
                        if not (isinstance(kid, pikepdf.Object) and kid.objgen in gone)
                    ]
                )
            if removed:
                page.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
        except Exception as exc:
            # A half-edited page must not be saved, so this fails the step.
            self.raise_adapter_error(f"could not mark a page's decorative figures: {exc}")

    def _can_remove(self, figure: pikepdf.Object, owners: pikepdf.Object, mcid: int) -> bool:
        """Takes: a figure, its page's ParentTree entry and its MCID. Returns: whether the
        struct tree agrees about the figure well enough to take it out.
        """
        parent = figure.get("/P")
        return (
            parent is not None
            and str(parent.get("/S", "")) in _ARTIFACT_SAFE_PARENTS
            # Something else may refer to the element by its ID.
            and "/ID" not in figure
            # Direct objects all share one object id, so siblings couldn't be told apart.
            and figure.is_indirect
            and any(self._is_same(kid, figure) for kid in struct_kids(parent))
            and mcid < len(owners)
            and isinstance(owners[mcid], pikepdf.Object)
            and self._is_same(owners[mcid], figure)
        )

    def _is_same(self, kid: object, element: pikepdf.Object) -> bool:
        """Takes: a `/K` entry and an element. Returns: whether the entry is that element."""
        return isinstance(kid, pikepdf.Object) and kid.objgen == element.objgen

    def _mcid_references(self, tree: pikepdf.Object) -> Counter[tuple[tuple[int, int], int]]:
        """Takes: the struct tree root. Returns: how many times it points at each
        (page object id, MCID). Nothing if it lists an element or a list of children
        twice: such a tree can't be trusted with removing content.
        """
        references: Counter[tuple[tuple[int, int], int]] = Counter()
        pending: list[tuple[object, pikepdf.Object | None, int]] = [(tree, None, 0)]
        seen: set[tuple[int, int]] = set()
        while pending:
            node, page, depth = pending.pop()
            if isinstance(node, int):
                if page is not None:
                    references[page.objgen, node] += 1
                continue
            if not isinstance(node, pikepdf.Dictionary) or depth > MAX_STRUCT_TREE_DEPTH:
                continue
            if not first_visit(node, seen):
                return Counter()
            page = node.get("/Pg", page)
            if "/MCID" in node:
                # With `/Stm` the MCID counts within a form's content, not the page's.
                if "/Stm" not in node:
                    pending.append((int(node.MCID), page, depth))
                continue
            kids = kids_if_list_unwalked(node, seen)
            if kids is None:
                return Counter()
            pending.extend((kid, page, depth + 1) for kid in kids)
        return references

    def _image_only_sequences(
        self, instructions: list, resources: pikepdf.Object
    ) -> dict[int, int]:
        """Finds the marked content that can safely become an artifact: not inside other
        marked content, and drawing exactly one image and nothing else.

        Takes: a page's instructions and resources. Returns: MCID to the position of the
        instruction that opens it.
        """
        xobjects: pikepdf.Object | dict = resources.get("/XObject", {})
        found: dict[int, int] = {}
        seen: Counter[int] = Counter()
        depth = 0
        opened: tuple[int, int] | None = None  # MCID and position of an outermost sequence
        image_count, only_an_image = 0, True
        for position, instruction in enumerate(instructions):
            operator = str(instruction.operator)
            if operator in ("BDC", "BMC"):
                mcid = marked_content_mcid(instruction.operands, resources)
                if mcid is not None:
                    seen[mcid] += 1
                if depth == 0 and mcid is not None:
                    opened, image_count, only_an_image = (mcid, position), 0, True
                elif depth > 0:
                    only_an_image = False
                depth += 1
            elif operator == "EMC":
                if depth == 0:
                    return {}  # unbalanced, so what encloses what can't be trusted
                depth -= 1
                if depth == 0 and opened is not None:
                    if only_an_image and image_count == 1:
                        found[opened[0]] = opened[1]
                    opened = None
            elif operator == "Do":
                xobject = xobjects.get(str(instruction.operands[0]))
                if xobject is not None and xobject.get("/Subtype") == pikepdf.Name.Image:
                    image_count += 1
                else:
                    only_an_image = False
            elif operator not in _NON_PAINTING_OPERATORS:
                only_an_image = False
        # An MCID used twice has content somewhere this wouldn't cover.
        return {mcid: position for mcid, position in found.items() if seen[mcid] == 1}

    def _sole_mcid(self, element: pikepdf.Object, page: pikepdf.Page) -> int | None:
        """Takes: a struct element and its page. Returns: its MCID if all it holds is one
        piece of that page's marked content, else None.
        """
        kids = struct_kids(element)
        if len(kids) != 1:
            return None
        if isinstance(kids[0], int):
            return kids[0]
        # A child element would be removed along with the figure while the ParentTree still
        # pointed at it, so only a direct reference to content counts.
        if "/MCID" not in kids[0]:
            return None
        mcids = self._mcids(element, page)
        return mcids[0] if mcids else None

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
        # pikepdf's object number is PyMuPDF's xref: both read the same unchanged file.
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
                mcid = marked_content_mcid(instruction.operands, resources)
                if mcid is not None:
                    current = mcid
                open_sequences.append(current)
            elif operator == "EMC" and open_sequences:
                open_sequences.pop()
            elif operator == "Do" and current is not None and len(drawn[current]) < 2:
                name = str(instruction.operands[0])
                if name in xobjects:
                    drawn[current].append(xobjects[name])
        return drawn

    def _mcids(
        self,
        element: pikepdf.Object,
        page: pikepdf.Page,
        *,
        depth: int = 0,
        seen: set[tuple[int, int]] | None = None,
    ) -> list[int]:
        """Finds the marked content that belongs to a struct element or its children.

        Takes: a struct element, its page and the object ids already walked (added to).
        Returns: the MCIDs on that page.
        """
        if depth > MAX_STRUCT_TREE_DEPTH:
            return []
        seen = set() if seen is None else seen
        mcids: list[int] = []
        for kid in kids_if_list_unwalked(element, seen) or []:
            if isinstance(kid, int):
                mcids.append(kid)
            elif isinstance(kid, pikepdf.Dictionary):
                kid_page = kid.get("/Pg")
                # `/Stm` means the MCID counts within a form's content, not the page's.
                if "/Stm" in kid or (kid_page is not None and kid_page.objgen != page.obj.objgen):
                    continue
                if "/MCID" in kid:
                    mcids.append(int(kid.MCID))
                elif first_visit(kid, seen):
                    mcids.extend(self._mcids(kid, page, depth=depth + 1, seen=seen))
        return mcids

    def _extract_candidate_image(
        self, doc: fitz.Document, page: fitz.Page, image: _EmbeddedImage | None
    ) -> tuple[bytes, ImageMediaType, bool]:
        """Takes: the document, the page and the figure's image (None renders the page).
        Returns: the image bytes, their media type, and whether they are a page render.
        """
        if image is None:
            return *self._render_page(page), True

        try:
            img_info = doc.extract_image(image.xref)
            resolved_media_type = _SUPPORTED_MEDIA_TYPES.get(img_info["ext"])
            # A soft mask holds the transparency, which the extracted image lacks.
            if resolved_media_type is None or img_info["smask"]:
                area = max(image.width * image.height, self._declared_area(doc, img_info["smask"]))
                if area > self.MAX_CONVERTED_SOURCE_AREA_PX:
                    raise ValueError("image too large to convert")
                jpeg = self._convert_to_jpeg(doc, image.xref, mask_xref=img_info["smask"])
                return jpeg, "image/jpeg", False
            return img_info["image"], resolved_media_type, False
        except Exception:
            return *self._render_page(page), True

    def _declared_area(self, doc: fitz.Document, xref: int) -> int:
        """Takes: the document and an image's xref (0 for none). Returns: the pixel area the
        image says it has.
        """
        if not xref:
            return 0
        width, height = (int(doc.xref_get_key(xref, key)[1]) for key in ("Width", "Height"))
        return width * height

    def _convert_to_jpeg(self, doc: fitz.Document, xref: int, *, mask_xref: int = 0) -> bytes:
        """Takes: the document, an image's xref and its soft mask's (0 for none).
        Returns: the image as JPEG bytes, on white where it is transparent.
        """
        # JPEG and Claude can't take every colour space (CMYK, say), so force RGB.
        pix = fitz.Pixmap(fitz.csRGB, fitz.Pixmap(doc, xref))
        scale = self.MAX_CONVERTED_SIDE_PX / max(pix.width, pix.height)
        if scale < 1:
            pix = fitz.Pixmap(
                pix, max(1, round(pix.width * scale)), max(1, round(pix.height * scale))
            )
        if not mask_xref:
            return pix.tobytes("jpg")

        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        mask_pix = fitz.Pixmap(doc, mask_xref)
        mask = Image.frombytes("L", (mask_pix.width, mask_pix.height), mask_pix.samples)
        on_white = Image.new("RGB", image.size, "white")
        on_white.paste(image, mask=mask.resize(image.size))
        output = io.BytesIO()
        on_white.save(output, format="JPEG")
        return output.getvalue()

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
        seen: set[tuple[int, int]] | None = None,
    ) -> None:
        """Takes: the PDF, a struct element, each page object id's index, the lists to fill,
        and the depth, inherited page and walked object ids (added to). Returns: nothing;
        each `<Figure>` under `node` that still needs alt text is added to `out` by page.
        """
        if depth > MAX_STRUCT_TREE_DEPTH or not isinstance(node, pikepdf.Dictionary):
            return

        seen = set() if seen is None else seen
        if not first_visit(node, seen):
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

        for kid in kids_if_list_unwalked(node, seen) or []:
            if isinstance(kid, pikepdf.Dictionary):
                self._collect_figure_elements(
                    pdf, kid, page_map, out, depth=depth + 1, inherited_page=pg_ref, seen=seen
                )

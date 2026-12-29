import re

import pikepdf

from remediation.adapters.base import ContentCheckAdapter
from remediation.marked_content import figures_needing_alt

VAGUE_LINK_RE = re.compile(
    r"^(click here|here|this link|read more|more|learn more|click|link)$",
    re.IGNORECASE,
)

VAGUE_LINK_ITEM = (
    "Vague hyperlink text detected: review links with text like 'click here', "
    "'here', or 'read more' — replace with descriptive anchor text"
)


MISSING_ALT_ITEM = "Images with no description: add alt text to {count}, on page(s) {pages}"


class PikePdfAdapter(ContentCheckAdapter):
    """Checks for content problems veraPDF cannot judge (DIC-3175). veraPDF only requires
    that a link or image has a description, not that the description means anything: it
    accepts the tagging engine's placeholder `image 4` (ADR 0055).
    """

    @property
    def name(self) -> str:
        return "pikepdf Adapter"

    def check(self, pdf_path: str) -> list[str]:
        try:
            with pikepdf.open(pdf_path) as pdf:
                has_vague_link = self._has_vague_link(pdf)
                missing_alt = self._missing_alt_item(pdf)
        except Exception as exc:
            self.raise_adapter_error(f"content check failed: {exc}")

        items = [VAGUE_LINK_ITEM] if has_vague_link else []
        return items + ([missing_alt] if missing_alt else [])

    def _missing_alt_item(self, pdf: pikepdf.Pdf) -> str | None:
        """Takes: an open PDF. Returns: the item naming the images still without a
        description, or None if there are none.
        """
        figures_by_page = figures_needing_alt(pdf)
        total = sum(len(figures) for figures in figures_by_page.values())
        if not total:
            return None
        pages = [str(page + 1) for page in sorted(p for p in figures_by_page if p is not None)]
        if None in figures_by_page:
            pages.append("unknown")
        return MISSING_ALT_ITEM.format(count=total, pages=", ".join(pages))

    def _has_vague_link(self, pdf: pikepdf.Pdf) -> bool:
        """Takes: an open PDF. Returns: whether any link's description is vague."""
        return any(
            isinstance(annot, pikepdf.Dictionary)
            and str(annot.get("/Subtype", "")) == "/Link"
            and VAGUE_LINK_RE.match(str(annot.get("/Contents", "")).strip())
            for page in pdf.pages
            for annot in page.get("/Annots", [])
        )

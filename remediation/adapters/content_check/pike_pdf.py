import re

import pikepdf

from remediation.adapters.base import ContentCheckAdapter

VAGUE_LINK_RE = re.compile(
    r"^(click here|here|this link|read more|more|learn more|click|link)$",
    re.IGNORECASE,
)

VAGUE_LINK_ITEM = (
    "Vague hyperlink text detected: review links with text like 'click here', "
    "'here', or 'read more' — replace with descriptive anchor text"
)


class PikePdfAdapter(ContentCheckAdapter):
    """Checks for content problems veraPDF cannot judge (DIC-3175). veraPDF only requires
    that a link has a description, not that the description means anything.
    """

    @property
    def name(self) -> str:
        return "pikepdf Adapter"

    def check(self, pdf_path: str) -> list[str]:
        try:
            with pikepdf.open(pdf_path) as pdf:
                has_vague_link = self._has_vague_link(pdf)
        except Exception as exc:
            self.raise_adapter_error(f"content check failed: {exc}")

        return [VAGUE_LINK_ITEM] if has_vague_link else []

    def _has_vague_link(self, pdf: pikepdf.Pdf) -> bool:
        """Takes: an open PDF. Returns: whether any link's description is vague."""
        return any(
            isinstance(annot, pikepdf.Dictionary)
            and str(annot.get("/Subtype", "")) == "/Link"
            and VAGUE_LINK_RE.match(str(annot.get("/Contents", "")).strip())
            for page in pdf.pages
            for annot in page.get("/Annots", [])
        )

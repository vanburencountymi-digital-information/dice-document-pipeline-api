import os

import pymupdf as fitz
import pytesseract
from PIL import Image

from remediation.adapters.base import PageOrientationAdapter, TurnResult

# A cautious floor: every answer at this or above was right on the test pages (ADR 0052).
MIN_CONFIDENCE = 2.0
RENDER_DPI = 150
# Caps the picture made of an oversized page, such as a plan sheet, to limit memory.
MAX_RENDER_SIDE_PIXELS = 2500
TIMEOUT_SECONDS = 60
# Tesseract's message for a page with too little writing to judge: a photo, or a near-blank page.
TOO_LITTLE_TEXT = "Too few characters"


class TesseractAdapter(PageOrientationAdapter):
    """Turns sideways and upside-down scanned pages upright, using Tesseract's orientation
    detection (ADR 0052). Only the page's `/Rotate` changes; the scan itself is not redrawn.
    """

    @property
    def name(self) -> str:
        return "Tesseract Adapter"

    def turn_upright(self, pdf_path: str, *, output_dir: str) -> TurnResult | None:
        try:
            with fitz.open(pdf_path) as doc:
                turned = [page.number + 1 for page in doc if self._turn_if_needed(page)]
                if not turned:
                    return None
                output_path = os.path.join(output_dir, os.path.basename(pdf_path))
                doc.save(output_path)
        except Exception as exc:
            self.raise_adapter_error(f"page orientation failed: {exc}")

        return TurnResult(output_path, turned)

    def _turn_if_needed(self, page: fitz.Page) -> bool:
        """Takes: a page. Turns it upright if it needs it. Returns: whether it was turned."""
        if not self._is_scanned(page):
            return False
        degrees = self._degrees_to_upright(self._render(page))
        if not degrees:
            return False
        page.set_rotation((page.rotation + degrees) % 360)
        return True

    def _is_scanned(self, page: fitz.Page) -> bool:
        """Takes: a page. Returns: whether it is a picture with no text of its own."""
        return bool(page.get_images()) and not page.get_text().strip()

    def _render(self, page: fitz.Page) -> Image.Image:
        """Takes: a page. Returns: a grey picture of it as a reader would see it."""
        longest_points = max(page.rect.width, page.rect.height)
        # A scale, not a `dpi`: that is a whole number, and 0 means "no limit" to PyMuPDF.
        zoom = min(RENDER_DPI / 72, MAX_RENDER_SIDE_PIXELS / longest_points)
        pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
        return Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)

    def _degrees_to_upright(self, picture: Image.Image) -> int:
        """Takes: a picture of a page. Returns: the clockwise turn that rights it, or 0 if it is
        upright or Tesseract cannot tell.
        """
        try:
            found = pytesseract.image_to_osd(
                picture, output_type=pytesseract.Output.DICT, timeout=TIMEOUT_SECONDS
            )
        except pytesseract.TesseractError as exc:
            if TOO_LITTLE_TEXT in exc.message:
                return 0
            raise
        return found["rotate"] if found["orientation_conf"] >= MIN_CONFIDENCE else 0

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any
from unittest.mock import create_autospec

import pikepdf
import pymupdf as fitz
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase
from PIL import Image

from remediation.adapters.base import AdapterError
from remediation.models import Remediation, RemediationArtifact


def write_fake_pdf(uri: str, content: bytes = b"%PDF-1.4 fake content") -> None:
    """Ensures real bytes exist in `default_storage` at `uri`. `ArtifactService.
    local_input_copy` performs a real storage read, so any test exercising a step's
    `run()` needs actual content behind the URI, not just a DB field set to an arbitrary
    string — a `default_storage.path()`-based approach never needed this, since it was
    pure string math with no I/O.

    Prefer `RemediationFactory(with_stored_file=True, ...)` over calling this directly;
    this is kept as a standalone function for cases
    decoupled from a specific factory call, e.g. `assert_step_continues_on_adapter_error`
    below, which takes a bare `pdf_uri` argument.
    """
    if not default_storage.exists(uri):
        default_storage.save(uri, ContentFile(content))


def fake_adapter_output(filename: str = "test.pdf", content: bytes = b"%PDF-1.4 repaired"):
    """Builds a `side_effect` for a mocked adapter method that "produces a file"
    (`repair`/`finalize`/`extract`/`write_alt_text`). `ArtifactService.persist_output` now
    reads the adapter's returned path back off local disk to upload it, so a mock's
    `return_value` can no longer be a made-up string — it has to be a real file. The real
    `output_dir` is only known once `run()` actually creates its `tempfile.TemporaryDirectory()`,
    so this writes into whatever `output_dir` the call is actually made with, not a
    pre-computed one.
    """

    def _side_effect(*_args: Any, output_dir: str, **_kwargs: Any) -> str:
        output_path = os.path.join(output_dir, filename)
        with open(output_path, "wb") as f:
            f.write(content)
        return output_path

    return _side_effect


def assert_step_continues_on_adapter_error(
    test_case: TestCase,
    *,
    service_cls: type,
    adapter_cls: type,
    mock_method_name: str,
    step: RemediationArtifact.Step,
    remediation: Remediation,
    pdf_uri: str,
) -> None:
    """Shared proof of ADR 0013's "a failed step doesn't abort the pipeline" contract, for
    any step whose `run()` is "call one adapter method, hand back `pdf_uri` unchanged on
    failure" (`OCRService`/`FontRepairService`/`MetadataService`/`LinkService`).
    `AltTextService` isn't a candidate here — it has two independent failure points
    (`collect_figures` vs. `describe`) and a second `client` collaborator, not just one
    adapter call, so it keeps its own dedicated tests.
    """
    write_fake_pdf(pdf_uri)
    adapter = create_autospec(adapter_cls, spec_set=True)
    getattr(adapter, mock_method_name).side_effect = AdapterError("boom")

    result = service_cls(adapter=adapter).run(remediation, pdf_uri=pdf_uri)

    test_case.assertEqual(result, pdf_uri)
    artifact = remediation.artifacts.get(step=step)
    test_case.assertEqual(artifact.status, RemediationArtifact.StepStatus.FAILED)
    test_case.assertEqual(artifact.error, "boom")


def make_tagged_pdf(path: Path, pages: list[dict[str, Any]]) -> Path:
    """Writes a small PDF whose pages have known text and a known structure tree, so the
    quality report can be checked against exact numbers.

    Each page is `{"text": str, "tags": [...]}`. A tag is `("H1",)` (or any heading or `"P"`),
    `("L", item_count)`, `("Table", header_cell_count)` or `("Figure", alt_text)`. Leave out
    "tags" for no structure on that page.
    """
    doc = fitz.open()
    for page in pages:
        doc.new_page().insert_text((72, 72), page.get("text", ""))
    doc.save(str(path))
    doc.close()

    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        document = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Document)
        )
        document.K = pikepdf.Array()

        def element(tag: str, page: pikepdf.Page, **extra: Any) -> pikepdf.Object:
            return pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name.StructElem, S=pikepdf.Name("/" + tag), Pg=page.obj, **extra
                )
            )

        for page, spec in zip(pdf.pages, pages, strict=True):
            for tag, *args in spec.get("tags", []):
                if tag == "L":
                    node = element(
                        "L", page, K=pikepdf.Array([element("LI", page) for _ in range(args[0])])
                    )
                elif tag == "Table":
                    cells = [element("TH", page) for _ in range(args[0])] or [element("TD", page)]
                    node = element(
                        "Table",
                        page,
                        K=pikepdf.Array([element("TR", page, K=pikepdf.Array(cells))]),
                    )
                elif tag == "Figure":
                    node = element(
                        "Figure", page, **({"Alt": pikepdf.String(args[0])} if args[0] else {})
                    )
                else:
                    node = element(tag, page)
                document.K.append(node)

        pdf.Root.StructTreeRoot = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot, K=document)
        )
        pdf.Root.MarkInfo = pikepdf.Dictionary(Marked=True)
        pdf.save(path)
    return path


def show_text_operators(text: str, y: int = 700) -> str:
    """Content stream operators that show `text` on its own line.

    Takes: text (str), y (int, height on the page).
    Returns: str.
    """
    return f"BT /F1 12 Tf 72 {y} Td ({text}) Tj ET"


def make_content_pdf(path: Path, content: str, *, form: str | None = None) -> Path:
    """Writes a one-page PDF with exactly this content stream, for marked-content checks.
    Font /F1 is available, /Named is a property list with an MCID, and `form` is the
    content of a form XObject drawn with `/Fm1 Do`.

    Takes: path (Path to write), content (str), form (str or None).
    Returns: Path, the same as `path`.
    """
    pdf = pikepdf.new()
    font = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica
        )
    )
    resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=font),
        Properties=pikepdf.Dictionary(Named=pikepdf.Dictionary(MCID=0)),
    )
    if form is not None:
        xobject = pdf.make_stream(form.encode())
        xobject.Type = pikepdf.Name.XObject
        xobject.Subtype = pikepdf.Name.Form
        xobject.BBox = pikepdf.Array([0, 0, 612, 792])
        xobject.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        resources.XObject = pikepdf.Dictionary(Fm1=xobject)
    page = pdf.add_blank_page(page_size=(612, 792))
    page.obj.Resources = resources
    page.obj.Contents = pdf.make_stream(content.encode())
    pdf.save(path)
    return path


# Simple, clearly different outlines (1000-unit em) for the outline-matching tests.
SHAPES: dict[str, list[tuple[int, int]]] = {
    "triangle": [(100, 0), (500, 0), (300, 700)],
    "square": [(100, 0), (500, 0), (500, 700), (100, 700)],
    "bar": [(50, 0), (550, 0), (550, 200), (50, 200)],
    "sliver": [(100, 0), (140, 0), (520, 700), (480, 700)],
}


def build_shape_font(
    glyphs: list[str | None],
    *,
    characters: dict[str, int] | None = None,
    advance: int = 600,
) -> bytes:
    """Builds a small TrueType font. `glyphs[i]` names a `SHAPES` outline for glyph id `i + 1`
    (`None` = blank glyph); glyph 0 is `.notdef`. `characters` maps a shape name to the Unicode
    character it should draw in the font's `cmap` (a reference font) — leave it out to build a
    stripped font with no `cmap`, like the subsetted fonts we repair.
    """
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    def outline(points: list[tuple[int, int]] | None):
        pen = TTGlyphPen(None)
        if points:
            pen.moveTo(points[0])
            for point in points[1:]:
                pen.lineTo(point)
            pen.closePath()
        return pen.glyph()

    names = [".notdef"] + [f"g{i}" for i in range(1, len(glyphs) + 1)]
    outlines = {".notdef": outline(None)}
    cmap = {}
    for name, shape in zip(names[1:], glyphs, strict=True):
        outlines[name] = outline(SHAPES[shape] if shape else None)
        if shape and characters and shape in characters:
            cmap[characters[shape]] = name
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap(cmap)
    fb.setupGlyf(outlines)
    fb.setupHorizontalMetrics({name: (advance, 0) for name in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Test", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    buf = io.BytesIO()
    fb.save(buf)
    return buf.getvalue()


def make_scan_pdf(path: Path, *, turned: int = 0, rotate_flag: int = 0, words: bool = True) -> Path:
    """A one-page "scan": an image of a page of text, with no text layer.

    Takes: where to write it, then how the page is turned and what is on it. Returns: that path.

    `turned` is how far the picture was turned counter-clockwise, `rotate_flag` the page's
    `/Rotate`. With `words=False` the picture holds a shape and nothing to read.
    """
    with fitz.open() as source:
        page = source.new_page(width=612, height=792)
        if words:
            for line in range(18):
                page.insert_text(
                    (54, 72 + line * 36),
                    "The county board will meet on Tuesday to hear comments.",
                    fontsize=16,
                )
        else:
            page.draw_circle((306, 396), 150, fill=(0.5, 0.5, 0.5))
        pixmap = page.get_pixmap(dpi=150, colorspace=fitz.csGRAY)
    picture = Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)
    picture = picture.rotate(turned, expand=True)
    buffer = io.BytesIO()
    picture.save(buffer, format="PNG")
    with fitz.open() as scan:
        page = scan.new_page(width=picture.width * 72 / 150, height=picture.height * 72 / 150)
        page.insert_image(page.rect, stream=buffer.getvalue())
        page.set_rotation(rotate_flag)
        scan.save(path)
    return path

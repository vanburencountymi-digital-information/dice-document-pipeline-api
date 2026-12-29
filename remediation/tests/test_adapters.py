from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from unittest.mock import patch

import pikepdf
import pymupdf as fitz
from django.test import SimpleTestCase, override_settings
from parameterized import parameterized
from PIL import Image

from remediation.adapters.alt_text.claude_vision import PROMPT, REPLY_SCHEMA, ClaudeVisionClient
from remediation.adapters.alt_text.pike_pdf import (
    PikePdfAdapter as AltTextPikePdfAdapter,
)
from remediation.adapters.base import (
    Adapter,
    AdapterError,
    AltText,
    FigureCandidate,
    NoDescriptionError,
    TurnResult,
)
from remediation.adapters.content_check.pike_pdf import (
    PikePdfAdapter as ContentCheckPikePdfAdapter,
)
from remediation.adapters.font_repair.pike_pdf import (
    PikePdfAdapter as FontRepairPikePdfAdapter,
)
from remediation.adapters.font_repair.pike_pdf import _build_tounicode_cmap
from remediation.adapters.link.pike_pdf import PikePdfAdapter as LinkPikePdfAdapter
from remediation.adapters.metadata.pike_pdf import PikePdfAdapter
from remediation.adapters.ocr.open_data_loader import OpenDataLoaderAdapter
from remediation.adapters.page_orientation.tesseract import (
    MAX_RENDER_SIDE_PIXELS,
    TesseractAdapter,
)
from remediation.adapters.verification.severity import Severity
from remediation.adapters.verification.vera_pdf import VeraPDFAdapter
from remediation.tests.factories import ClaudeReplyFactory
from remediation.tests.helpers import build_shape_font, make_scan_pdf
from remediation.verification_types import FailedRule

COMPLIANT_REPORT = """<?xml version="1.0" encoding="utf-8"?>
<report>
  <jobs>
    <job>
      <validationReport isCompliant="true"></validationReport>
    </job>
  </jobs>
</report>
"""

NONCOMPLIANT_REPORT = """<?xml version="1.0" encoding="utf-8"?>
<report>
  <jobs>
    <job>
      <validationReport isCompliant="false"></validationReport>
    </job>
  </jobs>
</report>
"""

# Trimmed from a real veraPDF 1.30.2 run against
# remediation/tests/fixtures/edge-cases/page9-broken-tounicode-offset29.pdf — two failed rules
# across different clauses, each with its own `failedChecks` count.
MULTI_RULE_REPORT = """<?xml version="1.0" encoding="utf-8"?>
<report>
  <buildInformation>
    <releaseDetails id="core" version="1.30.2" buildDate="2026-06-03T10:43:00Z"></releaseDetails>
  </buildInformation>
  <jobs>
    <job>
      <validationReport isCompliant="false">
        <details passedRules="98" failedRules="2" passedChecks="829" failedChecks="45">
          <rule specification="ISO 14289-1:2014" clause="7.1" testNumber="11" status="failed" failedChecks="1" tags="structure">
            <description>StructTreeRoot entry is not present in the document catalog</description>
            <object>PDDocument</object>
            <test>containsStructTreeRoot == true</test>
            <check status="failed">
              <context>root/document[0]</context>
              <errorMessage>StructTreeRoot entry is not present in the document catalog</errorMessage>
            </check>
          </rule>
          <rule specification="ISO 14289-1:2014" clause="7.21.7" testNumber="1" status="failed" failedChecks="44" tags="font">
            <description>The glyph can not be mapped to Unicode</description>
            <object>Glyph</object>
            <test>toUnicode != null</test>
            <check status="failed">
              <context>root/.../usedGlyphs[0]</context>
              <errorMessage>The glyph can not be mapped to Unicode</errorMessage>
            </check>
          </rule>
        </details>
      </validationReport>
    </job>
  </jobs>
</report>
"""


def _completed_process(
    *, returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["verapdf"], returncode=returncode, stdout=stdout, stderr=stderr
    )


class _ConcreteAdapter(Adapter):
    """Minimal concrete `Adapter` — just enough to satisfy the ABC, so the shared
    `raise_adapter_error` path can be tested once, independent of any real adapter."""

    @property
    def name(self) -> str:
        return "concrete test adapter"


class AdapterTests(SimpleTestCase):
    def test_raise_adapter_error_raises_adapter_error_with_message(self) -> None:
        with self.assertRaisesMessage(AdapterError, "boom"):
            _ConcreteAdapter().raise_adapter_error("boom")


class VeraPDFAdapterTests(SimpleTestCase):
    @parameterized.expand(
        [
            ("compliant", COMPLIANT_REPORT, True),
            ("noncompliant", NONCOMPLIANT_REPORT, False),
        ]
    )
    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_reads_compliance_from_report(
        self, _name, report_xml, expected, mock_run
    ) -> None:
        mock_run.return_value = _completed_process(returncode=0, stdout=report_xml)

        outcome = VeraPDFAdapter().validate("/tmp/document.pdf")

        self.assertEqual(outcome.is_compliant, expected)
        self.assertEqual(outcome.failed_rules, [])

    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_parses_failed_rules_across_different_clauses(self, mock_run) -> None:
        mock_run.return_value = _completed_process(stdout=MULTI_RULE_REPORT)

        outcome = VeraPDFAdapter().validate("/tmp/document.pdf")

        self.assertEqual(
            outcome.failed_rules,
            [
                FailedRule(
                    clause="7.1",
                    test_number="11",
                    description="StructTreeRoot entry is not present in the document catalog",
                    failed_checks=1,
                    severity=Severity.CRITICAL,
                ),
                FailedRule(
                    clause="7.21.7",
                    test_number="1",
                    description="The glyph can not be mapped to Unicode",
                    failed_checks=44,
                    severity=Severity.MINOR,
                ),
            ],
        )

    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_parses_verapdf_version_from_build_information(self, mock_run) -> None:
        mock_run.return_value = _completed_process(stdout=MULTI_RULE_REPORT)

        outcome = VeraPDFAdapter().validate("/tmp/document.pdf")

        self.assertEqual(outcome.verapdf_version, "1.30.2")

    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_defaults_verapdf_version_when_build_information_missing(
        self, mock_run
    ) -> None:
        mock_run.return_value = _completed_process(stdout=COMPLIANT_REPORT)

        outcome = VeraPDFAdapter().validate("/tmp/document.pdf")

        self.assertEqual(outcome.verapdf_version, "")

    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_returns_empty_failed_rules_when_no_details_element(self, mock_run) -> None:
        mock_run.return_value = _completed_process(stdout=NONCOMPLIANT_REPORT)

        outcome = VeraPDFAdapter().validate("/tmp/document.pdf")

        self.assertEqual(outcome.failed_rules, [])

    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_invokes_verapdf_with_flavour_and_xml_format(self, mock_run) -> None:
        mock_run.return_value = _completed_process(stdout=COMPLIANT_REPORT)

        VeraPDFAdapter(flavour="ua1").validate("/tmp/document.pdf")

        mock_run.assert_called_once_with(
            ["verapdf", "--flavour", "ua1", "--format", "xml", "/tmp/document.pdf"],
            capture_output=True,
            text=True,
        )

    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_raises_when_verapdf_not_installed(self, mock_run) -> None:
        mock_run.side_effect = FileNotFoundError()

        with self.assertRaises(AdapterError):
            VeraPDFAdapter().validate("/tmp/document.pdf")

    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_raises_for_empty_output(self, mock_run) -> None:
        mock_run.return_value = _completed_process(returncode=9, stdout="", stderr="boom")

        with self.assertRaises(AdapterError):
            VeraPDFAdapter().validate("/tmp/document.pdf")

    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_raises_for_unparseable_xml(self, mock_run) -> None:
        mock_run.return_value = _completed_process(stdout="not xml")

        with self.assertRaises(AdapterError):
            VeraPDFAdapter().validate("/tmp/document.pdf")

    @patch("remediation.adapters.verification.vera_pdf.subprocess.run", autospec=True)
    def test_validate_raises_when_report_has_no_validation_report(self, mock_run) -> None:
        mock_run.return_value = _completed_process(stdout="<report><jobs></jobs></report>")

        with self.assertRaises(AdapterError):
            VeraPDFAdapter().validate("/tmp/document.pdf")


class OpenDataLoaderAdapterTests(SimpleTestCase):
    def setUp(self) -> None:
        self.output_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.output_dir, ignore_errors=True)

    def _write_output(self, name: str) -> str:
        path = os.path.join(self.output_dir, name)
        with open(path, "w") as f:
            f.write("fake pdf output")
        return path

    @patch("remediation.adapters.ocr.open_data_loader.opendataloader_pdf.convert", autospec=True)
    def test_extract_returns_path_to_matching_output_pdf(self, mock_convert) -> None:
        mock_convert.side_effect = lambda **kwargs: self._write_output("document.pdf")

        result = OpenDataLoaderAdapter().extract(
            "/tmp/input/document.pdf", output_dir=self.output_dir
        )

        self.assertEqual(result, os.path.join(self.output_dir, "document.pdf"))

    @patch("remediation.adapters.ocr.open_data_loader.opendataloader_pdf.convert", autospec=True)
    def test_extract_invokes_convert_with_hybrid_mode_and_tagged_pdf_format(
        self, mock_convert
    ) -> None:
        mock_convert.side_effect = lambda **kwargs: self._write_output("document.pdf")

        OpenDataLoaderAdapter().extract("/tmp/input/document.pdf", output_dir=self.output_dir)

        mock_convert.assert_called_once_with(
            input_path=["/tmp/input/document.pdf"],
            output_dir=self.output_dir,
            format="tagged-pdf",
            hybrid="docling-fast",
        )

    @patch("remediation.adapters.ocr.open_data_loader.opendataloader_pdf.convert", autospec=True)
    def test_extract_passes_hybrid_url_when_configured(self, mock_convert) -> None:
        mock_convert.side_effect = lambda **kwargs: self._write_output("document.pdf")

        OpenDataLoaderAdapter(hybrid_url="http://opendataloader-hybrid:5002").extract(
            "/tmp/input/document.pdf", output_dir=self.output_dir
        )

        mock_convert.assert_called_once_with(
            input_path=["/tmp/input/document.pdf"],
            output_dir=self.output_dir,
            format="tagged-pdf",
            hybrid="docling-fast",
            hybrid_url="http://opendataloader-hybrid:5002",
        )

    @patch("remediation.adapters.ocr.open_data_loader.opendataloader_pdf.convert", autospec=True)
    def test_extract_renames_output_to_match_input_stem(self, mock_convert) -> None:
        mock_convert.side_effect = lambda **kwargs: self._write_output("document_extracted.pdf")

        result = OpenDataLoaderAdapter().extract(
            "/tmp/input/document.pdf", output_dir=self.output_dir
        )

        expected_path = os.path.join(self.output_dir, "document.pdf")
        self.assertEqual(result, expected_path)
        self.assertTrue(os.path.exists(expected_path))
        self.assertFalse(os.path.exists(os.path.join(self.output_dir, "document_extracted.pdf")))

    @patch("remediation.adapters.ocr.open_data_loader.opendataloader_pdf.convert", autospec=True)
    def test_extract_raises_when_no_output_produced(self, mock_convert) -> None:
        with self.assertRaises(AdapterError):
            OpenDataLoaderAdapter().extract("/tmp/input/document.pdf", output_dir=self.output_dir)

    @patch("remediation.adapters.ocr.open_data_loader.opendataloader_pdf.convert", autospec=True)
    def test_extract_raises_when_multiple_candidate_outputs(self, mock_convert) -> None:
        def _write_two(**kwargs):
            self._write_output("document.pdf")
            self._write_output("document_2.pdf")

        mock_convert.side_effect = _write_two

        with self.assertRaises(AdapterError):
            OpenDataLoaderAdapter().extract("/tmp/input/document.pdf", output_dir=self.output_dir)

    @patch("remediation.adapters.ocr.open_data_loader.opendataloader_pdf.convert", autospec=True)
    def test_extract_wraps_underlying_exception_in_adapter_error(self, mock_convert) -> None:
        mock_convert.side_effect = Exception("java not found")

        with self.assertRaisesMessage(AdapterError, "opendataloader-pdf failed: java not found"):
            OpenDataLoaderAdapter().extract("/tmp/input/document.pdf", output_dir=self.output_dir)

    @patch("remediation.adapters.ocr.open_data_loader.opendataloader_pdf.convert", autospec=True)
    def test_extract_includes_stderr_from_called_process_error(self, mock_convert) -> None:
        mock_convert.side_effect = subprocess.CalledProcessError(
            returncode=1, cmd=["java", "-jar", "cli.jar"], stderr="Exception in thread main"
        )

        with self.assertRaisesMessage(AdapterError, "Exception in thread main"):
            OpenDataLoaderAdapter().extract("/tmp/input/document.pdf", output_dir=self.output_dir)

    @patch("remediation.adapters.ocr.open_data_loader.opendataloader_pdf.convert", autospec=True)
    def test_extract_decodes_bytes_stderr_from_called_process_error(self, mock_convert) -> None:
        mock_convert.side_effect = subprocess.CalledProcessError(
            returncode=1, cmd=["java", "-jar", "cli.jar"], stderr=b"Exception in thread main"
        )

        with self.assertRaisesMessage(AdapterError, "Exception in thread main"):
            OpenDataLoaderAdapter().extract("/tmp/input/document.pdf", output_dir=self.output_dir)


class PikePdfAdapterTests(SimpleTestCase):
    def setUp(self) -> None:
        self.input_dir = tempfile.mkdtemp()
        self.output_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.input_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.output_dir, ignore_errors=True)

    def _write_minimal_pdf(self, name: str = "document.pdf") -> str:
        path = os.path.join(self.input_dir, name)
        pdf = pikepdf.new()
        pdf.add_blank_page(page_size=(200, 200))
        pdf.save(path)
        return path

    def test_finalize_writes_output_under_input_basename(self) -> None:
        input_path = self._write_minimal_pdf("document.pdf")

        result = PikePdfAdapter().finalize(
            input_path, output_dir=self.output_dir, title="A Title", lang="en-us"
        )

        self.assertEqual(result, os.path.join(self.output_dir, "document.pdf"))
        self.assertTrue(os.path.exists(result))

    def test_finalize_sets_mark_info_lang_title_and_tab_order(self) -> None:
        input_path = self._write_minimal_pdf()

        result = PikePdfAdapter().finalize(
            input_path, output_dir=self.output_dir, title="A Title", lang="en-us"
        )

        with pikepdf.open(result) as pdf:
            self.assertTrue(pdf.Root.MarkInfo.Marked)
            self.assertEqual(str(pdf.Root.Lang), "en-us")
            self.assertTrue(pdf.Root.ViewerPreferences.DisplayDocTitle)
            with pdf.open_metadata() as meta:
                self.assertEqual(meta["dc:title"], "A Title")
                self.assertEqual(meta["pdfuaid:part"], "1")
            for page in pdf.pages:
                self.assertEqual(str(page["/Tabs"]), "/S")

    def test_finalize_raises_adapter_error_for_unopenable_pdf(self) -> None:
        bad_path = os.path.join(self.input_dir, "not-a-pdf.pdf")
        with open(bad_path, "w") as f:
            f.write("not a pdf")

        with self.assertRaises(AdapterError):
            PikePdfAdapter().finalize(
                bad_path, output_dir=self.output_dir, title="A Title", lang="en-us"
            )


class LinkAdapterTests(SimpleTestCase):
    def setUp(self) -> None:
        self.input_dir = tempfile.mkdtemp()
        self.output_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.input_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.output_dir, ignore_errors=True)

    def _write_pdf_with_link(self, name: str = "document.pdf", *, tagged: bool = True) -> str:
        path = os.path.join(self.input_dir, name)
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(200, 200))

        link_annot = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Link"),
                Rect=pikepdf.Array([0, 0, 10, 10]),
            )
        )
        page["/Annots"] = pikepdf.Array([link_annot])

        if tagged:
            pdf.Root.StructTreeRoot = pdf.make_indirect(
                pikepdf.Dictionary(Type=pikepdf.Name("/StructTreeRoot"), K=pikepdf.Array())
            )

        pdf.save(path)
        return path

    def test_repair_writes_output_under_input_basename(self) -> None:
        input_path = self._write_pdf_with_link()

        result = LinkPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        self.assertEqual(result, os.path.join(self.output_dir, "document.pdf"))
        self.assertTrue(os.path.exists(result))

    def test_repair_creates_link_struct_element_for_untagged_annotation(self) -> None:
        input_path = self._write_pdf_with_link()

        result = LinkPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        with pikepdf.open(result) as pdf:
            kids = list(pdf.Root.StructTreeRoot.K)
            self.assertEqual(len(kids), 1)
            link_elem = kids[0]
            self.assertEqual(str(link_elem.S), "/Link")
            objr = list(link_elem.K)[0]
            self.assertEqual(str(objr.Type), "/OBJR")
            self.assertEqual(str(objr.Obj.Subtype), "/Link")

    def test_repair_passes_through_unchanged_when_no_struct_tree_root(self) -> None:
        input_path = self._write_pdf_with_link(tagged=False)

        result = LinkPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        with pikepdf.open(result) as pdf:
            self.assertNotIn("/StructTreeRoot", pdf.Root)

    def test_repair_is_idempotent_on_already_tagged_annotation(self) -> None:
        input_path = self._write_pdf_with_link()
        adapter = LinkPikePdfAdapter()
        second_output_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, second_output_dir, ignore_errors=True)

        first_output = adapter.repair(input_path, output_dir=self.output_dir)
        second_output = adapter.repair(first_output, output_dir=second_output_dir)

        with pikepdf.open(second_output) as pdf:
            kids = list(pdf.Root.StructTreeRoot.K)
            self.assertEqual(len(kids), 1)

    def test_repair_ignores_non_link_annotations(self) -> None:
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(200, 200))
        link_annot = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Link"),
                Rect=pikepdf.Array([0, 0, 10, 10]),
            )
        )
        widget_annot = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Widget"),
                Rect=pikepdf.Array([0, 0, 10, 10]),
            )
        )
        page["/Annots"] = pikepdf.Array([link_annot, widget_annot])
        pdf.Root.StructTreeRoot = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name("/StructTreeRoot"), K=pikepdf.Array())
        )
        pdf.save(path)

        result = LinkPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            kids = list(out_pdf.Root.StructTreeRoot.K)
            self.assertEqual(len(kids), 1)
            self.assertEqual(str(kids[0].S), "/Link")

    def test_repair_raises_adapter_error_for_unopenable_pdf(self) -> None:
        bad_path = os.path.join(self.input_dir, "not-a-pdf.pdf")
        with open(bad_path, "w") as f:
            f.write("not a pdf")

        with self.assertRaises(AdapterError):
            LinkPikePdfAdapter().repair(bad_path, output_dir=self.output_dir)

    def test_repair_visits_an_element_listed_twice_only_once(self) -> None:
        input_path = self._write_pdf_with_link()
        with pikepdf.open(input_path, allow_overwriting_input=True) as pdf:
            child = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.Sect))
            pdf.Root.StructTreeRoot.K = pikepdf.Array([child, child])
            pdf.save(input_path)

        with patch.object(
            LinkPikePdfAdapter,
            "_collect_tagged_annotation_objids",
            autospec=True,
            side_effect=LinkPikePdfAdapter._collect_tagged_annotation_objids,
        ) as walk:
            LinkPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        # The root and the one child.
        self.assertEqual(walk.call_count, 2)

    def test_repair_walks_a_shared_list_of_children_only_once(self) -> None:
        input_path = self._write_pdf_with_link()
        with pikepdf.open(input_path, allow_overwriting_input=True) as pdf:
            shared = pdf.make_indirect(pikepdf.Array([pikepdf.Dictionary(S=pikepdf.Name.Sect)]))
            pdf.Root.StructTreeRoot.K = pikepdf.Array(
                [
                    pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.Sect, K=shared))
                    for _ in range(2)
                ]
            )
            pdf.save(input_path)

        with patch.object(
            LinkPikePdfAdapter,
            "_collect_tagged_annotation_objids",
            autospec=True,
            side_effect=LinkPikePdfAdapter._collect_tagged_annotation_objids,
        ) as walk:
            LinkPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        # The root, the two elements and the one child they share.
        self.assertEqual(walk.call_count, 4)


class FontRepairAdapterTests(SimpleTestCase):
    """The ToUnicode-repair tests below use synthetic Type0/Identity-H font dictionaries with
    no real `FontFile` — the adapter never inspects the font program for that repair, only the
    dictionary structure and the content stream's shown codes. The CIDSet-repair tests further
    down (`FontRepairAdapterCidSetTests`) *do* need a real, minimal embedded `FontFile2`, built
    with `fontTools.fontBuilder` — that repair reads the font program's actual glyph count.
    """

    def setUp(self) -> None:
        self.input_dir = tempfile.mkdtemp()
        self.output_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.input_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.output_dir, ignore_errors=True)

    def _identity_h_font(
        self,
        pdf: pikepdf.Pdf,
        *,
        tounicode: bool = False,
        descendant_subtype: str = "/CIDFontType2",
        encoding: str = "/Identity-H",
        base_font: str = "/Test+Synthetic",
    ) -> pikepdf.Object:
        descendant = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name(descendant_subtype),
            BaseFont=pikepdf.Name(base_font),
            CIDSystemInfo=pikepdf.Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
            CIDToGIDMap=pikepdf.Name("/Identity"),
        )
        font = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type0"),
            BaseFont=pikepdf.Name(base_font),
            Encoding=pikepdf.Name(encoding),
            DescendantFonts=pikepdf.Array([pdf.make_indirect(descendant)]),
        )
        if tounicode:
            font["/ToUnicode"] = pdf.make_indirect(pikepdf.Stream(pdf, b"already present"))
        return pdf.make_indirect(font)

    def _write_pdf_with_font(
        self,
        name: str,
        *,
        text: str,
        offset: int,
        tounicode: bool = False,
        descendant_subtype: str = "/CIDFontType2",
    ) -> str:
        """Writes a page whose content stream shows `text` via a synthetic Identity-H font,
        with each character's code shifted by `-offset` — so the correct recovery offset for
        the adapter to find is exactly `offset`.
        """
        path = os.path.join(self.input_dir, name)
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        page["/Resources"] = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=self._identity_h_font(
                    pdf, tounicode=tounicode, descendant_subtype=descendant_subtype
                )
            )
        )
        hex_codes = "".join(f"{ord(c) - offset:04X}" for c in text)
        content = f"BT /F1 12 Tf <{hex_codes}> Tj ET".encode("ascii")
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, content))
        pdf.save(path)
        return path

    def test_repair_writes_output_under_input_basename(self) -> None:
        input_path = self._write_pdf_with_font(
            "document.pdf", text="the department office please", offset=17
        )

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        self.assertEqual(result, os.path.join(self.output_dir, "document.pdf"))
        self.assertTrue(os.path.exists(result))

    def test_repair_recovers_tounicode_for_offset_encoded_font(self) -> None:
        # A phrase built entirely from the adapter's bundled common-word list, long enough to
        # clear MIN_USED_CODES — matches the real, confirmed repro (constant per-font offset,
        # recovered via printable + word-hit coherence scoring), not a hand-picked shortcut.
        text = "please prepare the department form for the county board and file the request"
        input_path = self._write_pdf_with_font("document.pdf", text=text, offset=29)

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        with pikepdf.open(result) as pdf:
            font = pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertIn("/ToUnicode", font)
            cmap_bytes = bytes(font["/ToUnicode"].read_bytes())
            # Every code shown in the content stream should decode to its correct character.
            for char in text:
                code = ord(char) - 29
                self.assertIn(f"<{code:04X}> <{ord(char):04X}>".upper(), cmap_bytes.decode())

    def test_repair_leaves_font_untouched_when_already_has_tounicode(self) -> None:
        input_path = self._write_pdf_with_font(
            "document.pdf",
            text="please prepare the department form for the county board",
            offset=29,
            tounicode=True,
        )

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        with pikepdf.open(result) as pdf:
            font = pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertEqual(bytes(font["/ToUnicode"].read_bytes()), b"already present")

    def test_repair_leaves_font_untouched_when_no_confident_offset(self) -> None:
        # Random, non-language bytes — no constant offset should score above the confidence
        # threshold, so the font must be left exactly as it started: no fabricated mapping.
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        page["/Resources"] = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=self._identity_h_font(pdf))
        )
        # Codes chosen to be spread out and non-sequential — not derivable from any single
        # constant shift of real English text.
        codes = [0x1F3A, 0x0042, 0x7E01, 0x3C9B, 0x0511, 0x22F4, 0x6BAA, 0x0190, 0x4471, 0x2E0C]
        hex_codes = "".join(f"{c:04X}" for c in codes)
        content = f"BT /F1 12 Tf <{hex_codes}> Tj ET".encode("ascii")
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, content))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertNotIn("/ToUnicode", font)

    def test_repair_ignores_non_identity_cid_fonts(self) -> None:
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        simple_font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/TrueType"),
                BaseFont=pikepdf.Name("/Helvetica"),
                Encoding=pikepdf.Name("/WinAnsiEncoding"),
            )
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=simple_font))
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b"BT /F1 12 Tf (Hello) Tj ET"))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertNotIn("/ToUnicode", font)

    def test_repair_raises_adapter_error_for_unopenable_pdf(self) -> None:
        bad_path = os.path.join(self.input_dir, "not-a-pdf.pdf")
        with open(bad_path, "w") as f:
            f.write("not a pdf")

        with self.assertRaises(AdapterError):
            FontRepairPikePdfAdapter().repair(bad_path, output_dir=self.output_dir)

    def test_repair_recovers_tounicode_for_cidfonttype0_descendant(self) -> None:
        # _is_candidate explicitly accepts CFF-based CIDFontType0 too (confirmed real case:
        # CANKNL+HelveticaNeueLTStd-Lt), not just the TrueType CIDFontType2 every other test
        # here uses.
        text = "please prepare the department form for the county board and file the request"
        input_path = self._write_pdf_with_font(
            "document.pdf", text=text, offset=29, descendant_subtype="/CIDFontType0"
        )

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        with pikepdf.open(result) as pdf:
            font = pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertIn("/ToUnicode", font)

    def test_repair_recovers_tounicode_from_tj_array_operator(self) -> None:
        # TJ (array show with kerning adjustments) is how most real PDFs render justified
        # text — numeric kerning operands must be skipped, not mistaken for codes.
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        page["/Resources"] = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=self._identity_h_font(pdf))
        )
        text = "please prepare the department form for the county board and file the request"
        offset = 29
        mid = len(text) // 2
        hex_first = "".join(f"{ord(c) - offset:04X}" for c in text[:mid])
        hex_second = "".join(f"{ord(c) - offset:04X}" for c in text[mid:])
        content = f"BT /F1 12 Tf [<{hex_first}> -120 <{hex_second}>] TJ ET".encode("ascii")
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, content))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertIn("/ToUnicode", font)
            cmap_bytes = bytes(font["/ToUnicode"].read_bytes()).decode()
            for char in text:
                code = ord(char) - offset
                self.assertIn(f"<{code:04X}> <{ord(char):04X}>".upper(), cmap_bytes)

    def test_repair_recovers_wrong_case_when_words_are_split_across_show_operations(self) -> None:
        # Real, confirmed finding: when text is shown via several separate Tj calls (the normal
        # shape of a real content stream — one call per word/line) rather than one blob with
        # literal encoded spaces, the adapter's `None`-as-space boundary marker is offset-
        # invariant (it's always rendered as a literal space regardless of which offset is being
        # scored). That removes the printable-ratio gate's only way to disambiguate the true
        # offset from `offset - 32`, which decodes the same letters to their uppercase form —
        # and since word-hit matching is case-insensitive, both score identically. The scan
        # order (`range(-255, 256)`, ties won by the first/smaller candidate) then picks
        # `offset - 32` over the true offset. The result: codes get mapped to the UPPERCASE of
        # the character actually shown, not the lowercase original — silently wrong-case
        # extracted text, not a rejection. This documents that real behavior.
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        page["/Resources"] = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=self._identity_h_font(pdf))
        )
        offset = 29
        words = ["please", "prepare", "the", "department", "form", "for", "the", "county", "board"]

        def hex_for(word: str) -> str:
            return "".join(f"{ord(c) - offset:04X}" for c in word)

        show_ops = " ".join(f"<{hex_for(w)}> Tj" for w in words)
        content = f"BT /F1 12 Tf {show_ops} ET".encode("ascii")
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, content))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertIn("/ToUnicode", font)
            cmap_bytes = bytes(font["/ToUnicode"].read_bytes()).decode()
            for char in "".join(words):
                code = ord(char) - offset
                self.assertNotIn(f"<{code:04X}> <{ord(char):04X}>".upper(), cmap_bytes)
                self.assertIn(f"<{code:04X}> <{ord(char.upper()):04X}>".upper(), cmap_bytes)

    def test_repair_tounicode_coverage_for_font_shared_across_pages(self) -> None:
        # Real, confirmed finding: a subsetted embedded font is normally referenced from many
        # pages' /Resources (e.g. Arial-BoldMT on both page 9 and page 34 of the real BOC
        # packet this adapter was built for). `_repair_page_fonts` mutates the font dict in
        # place per page; once page 1's repair attaches /ToUnicode, `_is_candidate` rejects the
        # SAME font object on page 2 (it now "already has" ToUnicode) — so page 2's codes are
        # never looked at. This documents the actual result: page 1's codes are mapped
        # correctly, but codes used only on page 2 get no /ToUnicode entry at all.
        offset = 29
        page1_text = "please prepare the department form for the county board"
        page2_text = "the county resolution was approved and the motion passed"

        def hex_for(text: str) -> str:
            return "".join(f"{ord(c) - offset:04X}" for c in text)

        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        shared_font = self._identity_h_font(pdf)

        page1 = pdf.add_blank_page(page_size=(400, 200))
        page1["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=shared_font))
        page1["/Contents"] = pdf.make_indirect(
            pikepdf.Stream(pdf, f"BT /F1 12 Tf <{hex_for(page1_text)}> Tj ET".encode("ascii"))
        )

        page2 = pdf.add_blank_page(page_size=(400, 200))
        page2["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=shared_font))
        page2["/Contents"] = pdf.make_indirect(
            pikepdf.Stream(pdf, f"BT /F1 12 Tf <{hex_for(page2_text)}> Tj ET".encode("ascii"))
        )
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            cmap_bytes = bytes(font["/ToUnicode"].read_bytes()).decode()
            page1_chars = set(page1_text) - {" "}
            page2_only_chars = (set(page2_text) - {" "}) - page1_chars
            for char in page1_chars:
                code = ord(char) - offset
                self.assertIn(f"<{code:04X}> <{ord(char):04X}>".upper(), cmap_bytes)
            for char in page2_only_chars:
                code = ord(char) - offset
                self.assertNotIn(f"<{code:04X}>".upper(), cmap_bytes)

    def test_repair_recovers_two_distinct_fonts_on_one_page_independently(self) -> None:
        offset1, offset2 = 29, 5
        text1 = "please prepare the department form for the county board and file the request"
        text2 = "the board approved the resolution and the motion for the county office today"

        def hex_for(text: str, offset: int) -> str:
            return "".join(f"{ord(c) - offset:04X}" for c in text)

        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        page["/Resources"] = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=self._identity_h_font(pdf, base_font="/FontA"),
                F2=self._identity_h_font(pdf, base_font="/FontB"),
            )
        )
        content = (
            f"BT /F1 12 Tf <{hex_for(text1, offset1)}> Tj ET "
            f"BT /F2 12 Tf <{hex_for(text2, offset2)}> Tj ET"
        ).encode("ascii")
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, content))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font1 = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            font2 = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F2"]
            cmap1 = bytes(font1["/ToUnicode"].read_bytes()).decode()
            cmap2 = bytes(font2["/ToUnicode"].read_bytes()).decode()
            for char in text1:
                code = ord(char) - offset1
                self.assertIn(f"<{code:04X}> <{ord(char):04X}>".upper(), cmap1)
            for char in text2:
                code = ord(char) - offset2
                self.assertIn(f"<{code:04X}> <{ord(char):04X}>".upper(), cmap2)

    def test_repair_ignores_type0_font_with_non_identity_encoding(self) -> None:
        input_path = self._write_pdf_with_font(
            "document.pdf",
            text="please prepare the department form for the county board and file the request",
            offset=29,
        )
        # Rewrite the candidate font's /Encoding to a named (non-Identity) CMap after the fact —
        # simplest way to isolate just this one `_is_candidate` branch.
        with pikepdf.open(input_path, allow_overwriting_input=True) as pdf:
            font = pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            font["/Encoding"] = pikepdf.Name("/WinAnsiEncoding")
            pdf.save(input_path)

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertNotIn("/ToUnicode", font)

    def test_repair_ignores_type0_font_with_missing_descendant_fonts(self) -> None:
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type0"),
                BaseFont=pikepdf.Name("/Test"),
                Encoding=pikepdf.Name("/Identity-H"),
            )
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        text = "please prepare the department form for the county board and file the request"
        hex_codes = "".join(f"{ord(c) - 29:04X}" for c in text)
        page["/Contents"] = pdf.make_indirect(
            pikepdf.Stream(pdf, f"BT /F1 12 Tf <{hex_codes}> Tj ET".encode("ascii"))
        )
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertNotIn("/ToUnicode", font)

    def test_repair_handles_page_with_no_resources(self) -> None:
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        pdf.add_blank_page(page_size=(400, 200))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        self.assertTrue(os.path.exists(result))

    def test_repair_handles_page_with_resources_but_no_font(self) -> None:
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        page["/Resources"] = pikepdf.Dictionary()
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        self.assertTrue(os.path.exists(result))

    def test_repair_returns_before_parsing_content_stream_when_no_candidates(self) -> None:
        # No candidate fonts on the page — `_repair_page_fonts` should return before even
        # attempting to parse the content stream, so a garbage stream here must not raise.
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        simple_font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/TrueType"),
                BaseFont=pikepdf.Name("/Helvetica"),
            )
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=simple_font))
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b"\xff\xfe garbage not valid"))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        self.assertTrue(os.path.exists(result))

    def test_repair_raises_for_page_with_malformed_content_stream_even_when_other_pages_are_valid(
        self,
    ) -> None:
        # Real, confirmed finding: `_repair_page_fonts`'s try/except only wraps the
        # `parse_content_stream()` call itself (its own comment says "leave fonts untouched"),
        # but `parse_content_stream` is lazy — the actual decode error surfaces while iterating
        # tokens, outside that try/except. That exception propagates all the way out of
        # `repair()`'s per-page loop and is converted to an AdapterError, aborting repair for
        # the WHOLE document — not just skipping the one bad page, despite what the code's own
        # comment says. This documents the actual (not the intended) behavior.
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page1 = pdf.add_blank_page(page_size=(400, 200))
        page1["/Resources"] = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=self._identity_h_font(pdf, base_font="/FontC1"))
        )
        page1["/Contents"] = pdf.make_indirect(
            pikepdf.Stream(pdf, b"\xff\xfe\x00garbage(not valid content")
        )
        page2 = pdf.add_blank_page(page_size=(400, 200))
        page2["/Resources"] = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=self._identity_h_font(pdf, base_font="/FontC2"))
        )
        text = "please prepare the department form for the county board and file the request"
        hex_codes = "".join(f"{ord(c) - 29:04X}" for c in text)
        page2["/Contents"] = pdf.make_indirect(
            pikepdf.Stream(pdf, f"BT /F1 12 Tf <{hex_codes}> Tj ET".encode("ascii"))
        )
        pdf.save(path)

        with self.assertRaises(AdapterError):
            FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

    def test_repair_leaves_genuinely_unembedded_font_untouched(self) -> None:
        # Ties back to the diagnosed production failure (remediation 554fcae2-...): a simple
        # font with NO /FontFile, /FontFile2, or /FontFile3 at all is out of scope for this
        # adapter by design — it only repairs metadata on already-embedded fonts. This is a
        # living regression guard for that documented scope boundary, not an implicit side
        # effect of another test.
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        descriptor = pikepdf.Dictionary(
            Type=pikepdf.Name("/FontDescriptor"), FontName=pikepdf.Name("/ArialMT")
        )
        simple_font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/TrueType"),
                BaseFont=pikepdf.Name("/ArialMT"),
                Encoding=pikepdf.Name("/WinAnsiEncoding"),
                FontDescriptor=pdf.make_indirect(descriptor),
            )
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=simple_font))
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b"BT /F1 12 Tf (Hello) Tj ET"))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font_descriptor = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]["/FontDescriptor"]
            self.assertNotIn("/FontFile", font_descriptor)
            self.assertNotIn("/FontFile2", font_descriptor)
            self.assertNotIn("/FontFile3", font_descriptor)

    def test_repair_leaves_font_untouched_for_printable_but_non_word_codes(self) -> None:
        # The closest unit-test analog to the real KEEFEM+SymbolMT production failure: codes
        # that decode to printable characters under some offset (clearing the printable-ratio
        # gate) but never form recognizable common words (failing the word-hit gate) — distinct
        # from `test_repair_leaves_font_untouched_when_no_confident_offset`, which uses codes
        # that aren't reliably printable under any offset at all.
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        page["/Resources"] = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=self._identity_h_font(pdf))
        )
        offset = 20
        symbol_text = "zqx vbn wkl jft hrp myc"
        hex_codes = "".join(f"{ord(c) - offset:04X}" for c in symbol_text)
        content = f"BT /F1 12 Tf <{hex_codes}> Tj ET".encode("ascii")
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, content))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        with pikepdf.open(result) as out_pdf:
            font = out_pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            self.assertNotIn("/ToUnicode", font)


class FontRepairToUnicodeCmapBuilderTests(SimpleTestCase):
    """Direct unit tests of `_build_tounicode_cmap`, the pure CMap-building function — bypasses
    `_best_offset`'s own printable/word-hit gates entirely, since those gates cap any single
    real recovered font at well under 100 distinct codes (the codespace of printable output
    characters), making the >100-code chunking path unreachable through the full `repair()`
    pipeline in a realistic fixture.
    """

    def test_chunks_beyond_the_100_code_beginbfchar_block_limit(self) -> None:
        codes = list(range(0x2000, 0x2000 + 150))

        cmap_bytes = _build_tounicode_cmap(codes, offset=1)

        cmap_text = cmap_bytes.decode()
        self.assertEqual(cmap_text.count("beginbfchar"), 2)
        self.assertEqual(cmap_text.count("endbfchar"), 2)
        self.assertIn(f"<{codes[0]:04X}> <{codes[0] + 1:04X}>".upper(), cmap_text)
        self.assertIn(f"<{codes[-1]:04X}> <{codes[-1] + 1:04X}>".upper(), cmap_text)

    def test_filters_out_codes_whose_shifted_target_is_outside_the_bmp(self) -> None:
        codes = [0xFFFE, 0xFFFF]

        cmap_bytes = _build_tounicode_cmap(codes, offset=2)

        cmap_text = cmap_bytes.decode()
        self.assertNotIn("beginbfchar", cmap_text)


def _minimal_ttf_bytes(num_glyphs: int) -> bytes:
    """Builds a tiny, real, valid TrueType font program with exactly `num_glyphs` glyphs
    (including `.notdef`) — enough for `fontTools.ttLib.TTFont` to read back a real
    `numGlyphs`, which is what the CIDSet repair actually reads. Real font bytes, not a mock,
    since the repair's whole job is reading the font program truthfully.
    """
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((0, 500))
    pen.lineTo((500, 500))
    pen.closePath()
    glyph = pen.glyph()

    glyph_order = [".notdef"] + [f"glyph{i}" for i in range(1, num_glyphs)]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap({})
    fb.setupGlyf({name: glyph for name in glyph_order})
    fb.setupHorizontalMetrics({name: (500, 0) for name in glyph_order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Test", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()

    buf = io.BytesIO()
    fb.save(buf)
    return buf.getvalue()


def _pack_cidset(set_cids: set[int], num_bytes: int) -> bytes:
    result = bytearray(num_bytes)
    for cid in set_cids:
        byte_index, bit_index = divmod(cid, 8)
        result[byte_index] |= 1 << (7 - bit_index)
    return bytes(result)


class FontRepairAdapterCidSetTests(SimpleTestCase):
    def setUp(self) -> None:
        self.input_dir = tempfile.mkdtemp()
        self.output_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.input_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.output_dir, ignore_errors=True)

    def _write_pdf_with_cid_font(
        self,
        name: str = "document.pdf",
        *,
        num_glyphs: int = 5,
        cidset_bytes: bytes | None,
        no_fontfile: bool = False,
    ) -> str:
        path = os.path.join(self.input_dir, name)
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))

        descriptor = pikepdf.Dictionary(
            Type=pikepdf.Name("/FontDescriptor"), FontName=pikepdf.Name("/Test+Synthetic")
        )
        if not no_fontfile:
            font_data = _minimal_ttf_bytes(num_glyphs)
            descriptor["/FontFile2"] = pdf.make_indirect(pikepdf.Stream(pdf, font_data))
        if cidset_bytes is not None:
            descriptor["/CIDSet"] = pdf.make_indirect(pikepdf.Stream(pdf, cidset_bytes))

        descendant = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/CIDFontType2"),
            BaseFont=pikepdf.Name("/Test+Synthetic"),
            CIDSystemInfo=pikepdf.Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
            CIDToGIDMap=pikepdf.Name("/Identity"),
            FontDescriptor=pdf.make_indirect(descriptor),
        )
        font = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type0"),
            BaseFont=pikepdf.Name("/Test+Synthetic"),
            Encoding=pikepdf.Name("/Identity-H"),
            DescendantFonts=pikepdf.Array([pdf.make_indirect(descendant)]),
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pdf.make_indirect(font)))
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b""))
        pdf.save(path)
        return path

    def _cidset_bytes(self, result_path: str) -> bytes:
        with pikepdf.open(result_path) as pdf:
            font = pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            descriptor = font["/DescendantFonts"][0]["/FontDescriptor"]
            return bytes(descriptor["/CIDSet"].read_bytes())

    def test_repair_marks_every_glyph_present(self) -> None:
        # Only CIDs 0 and 1 marked, but the real font program has 5 glyphs (0-4) — matches the
        # real, confirmed defect: a CIDSet reflecting document usage, not the font program.
        input_path = self._write_pdf_with_cid_font(
            num_glyphs=5, cidset_bytes=_pack_cidset({0, 1}, num_bytes=1)
        )

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        self.assertEqual(self._cidset_bytes(result), _pack_cidset({0, 1, 2, 3, 4}, num_bytes=1))

    def test_repair_regenerates_cidset_that_is_too_short_to_represent_all_glyphs(self) -> None:
        # The real, worse-case instance found: a CIDSet stream too short to even represent the
        # font's actual glyph count (12 bytes for a font with 4685 glyphs, needing 586).
        input_path = self._write_pdf_with_cid_font(
            num_glyphs=20, cidset_bytes=_pack_cidset({0}, num_bytes=1)
        )

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        self.assertEqual(self._cidset_bytes(result), _pack_cidset(set(range(20)), num_bytes=3))

    def test_repair_leaves_already_correct_cidset_untouched(self) -> None:
        already_correct = _pack_cidset({0, 1, 2, 3, 4}, num_bytes=1)
        input_path = self._write_pdf_with_cid_font(num_glyphs=5, cidset_bytes=already_correct)

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        self.assertEqual(self._cidset_bytes(result), already_correct)

    def test_repair_skips_font_with_no_cidset(self) -> None:
        # Rule 7.21.4.2 only applies when a CIDSet exists at all — no CIDSet is not a defect.
        input_path = self._write_pdf_with_cid_font(num_glyphs=5, cidset_bytes=None)

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        with pikepdf.open(result) as pdf:
            font = pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]
            descriptor = font["/DescendantFonts"][0]["/FontDescriptor"]
            self.assertNotIn("/CIDSet", descriptor)

    def test_repair_skips_font_without_fontfile2(self) -> None:
        # No embedded FontFile2 (e.g. a CFF/FontFile3 font) — out of scope, left untouched.
        incomplete = _pack_cidset({0}, num_bytes=1)
        input_path = self._write_pdf_with_cid_font(cidset_bytes=incomplete, no_fontfile=True)

        result = FontRepairPikePdfAdapter().repair(input_path, output_dir=self.output_dir)

        self.assertEqual(self._cidset_bytes(result), incomplete)

    def test_repair_skips_font_with_non_type0_subtype_when_scanning_for_cidsets(self) -> None:
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        simple_font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/TrueType"),
                BaseFont=pikepdf.Name("/Helvetica"),
            )
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=simple_font))
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b""))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        self.assertTrue(os.path.exists(result))

    def test_repair_skips_type0_font_with_missing_descendant_fonts_when_scanning_for_cidsets(
        self,
    ) -> None:
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type0"),
                BaseFont=pikepdf.Name("/Test"),
                Encoding=pikepdf.Name("/Identity-H"),
            )
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b""))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        self.assertTrue(os.path.exists(result))

    def test_repair_skips_descendant_font_with_no_font_descriptor(self) -> None:
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        descendant = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/CIDFontType2"),
            BaseFont=pikepdf.Name("/Test"),
            CIDSystemInfo=pikepdf.Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
            CIDToGIDMap=pikepdf.Name("/Identity"),
        )
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type0"),
                BaseFont=pikepdf.Name("/Test"),
                Encoding=pikepdf.Name("/Identity-H"),
                DescendantFonts=pikepdf.Array([pdf.make_indirect(descendant)]),
            )
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b""))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        self.assertTrue(os.path.exists(result))

    def test_repair_leaves_cidset_untouched_for_unparseable_fontfile2(self) -> None:
        # A corrupt/garbage FontFile2 — fontTools can't read a glyph count from it, so the
        # repair must decline (never guess) rather than crash the whole document.
        incomplete = _pack_cidset({0}, num_bytes=1)
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        descriptor = pikepdf.Dictionary(
            Type=pikepdf.Name("/FontDescriptor"), FontName=pikepdf.Name("/Test")
        )
        descriptor["/FontFile2"] = pdf.make_indirect(
            pikepdf.Stream(pdf, b"not a real font file, just garbage bytes")
        )
        descriptor["/CIDSet"] = pdf.make_indirect(pikepdf.Stream(pdf, incomplete))
        descendant = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/CIDFontType2"),
            BaseFont=pikepdf.Name("/Test"),
            CIDSystemInfo=pikepdf.Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
            CIDToGIDMap=pikepdf.Name("/Identity"),
            FontDescriptor=pdf.make_indirect(descriptor),
        )
        font = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type0"),
            BaseFont=pikepdf.Name("/Test"),
            Encoding=pikepdf.Name("/Identity-H"),
            DescendantFonts=pikepdf.Array([pdf.make_indirect(descendant)]),
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pdf.make_indirect(font)))
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b""))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        self.assertEqual(self._cidset_bytes(result), incomplete)

    def test_repair_deduplicates_cidset_repair_for_descriptor_shared_across_pages(self) -> None:
        # Confirms `_repair_cidsets`'s documented dedup (`seen_descriptor_ids`) actually
        # produces a fully and correctly repaired CIDSet on both pages, not just that the
        # dedup bookkeeping exists in the code.
        path = os.path.join(self.input_dir, "document.pdf")
        pdf = pikepdf.new()
        font_data = _minimal_ttf_bytes(5)
        descriptor = pikepdf.Dictionary(
            Type=pikepdf.Name("/FontDescriptor"), FontName=pikepdf.Name("/Test")
        )
        descriptor["/FontFile2"] = pdf.make_indirect(pikepdf.Stream(pdf, font_data))
        descriptor["/CIDSet"] = pdf.make_indirect(
            pikepdf.Stream(pdf, _pack_cidset({0, 1}, num_bytes=1))
        )
        descendant = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/CIDFontType2"),
            BaseFont=pikepdf.Name("/Test"),
            CIDSystemInfo=pikepdf.Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
            CIDToGIDMap=pikepdf.Name("/Identity"),
            FontDescriptor=pdf.make_indirect(descriptor),
        )
        shared_font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type0"),
                BaseFont=pikepdf.Name("/Test"),
                Encoding=pikepdf.Name("/Identity-H"),
                DescendantFonts=pikepdf.Array([pdf.make_indirect(descendant)]),
            )
        )

        page1 = pdf.add_blank_page(page_size=(400, 200))
        page1["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=shared_font))
        page1["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b""))
        page2 = pdf.add_blank_page(page_size=(400, 200))
        page2["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=shared_font))
        page2["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b""))
        pdf.save(path)

        result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)

        expected = _pack_cidset({0, 1, 2, 3, 4}, num_bytes=1)
        with pikepdf.open(result) as out_pdf:
            for page in out_pdf.pages:
                font = page.obj["/Resources"]["/Font"]["/F1"]
                descriptor_out = font["/DescendantFonts"][0]["/FontDescriptor"]
                self.assertEqual(bytes(descriptor_out["/CIDSet"].read_bytes()), expected)


class FontRepairOutlineFallbackTests(SimpleTestCase):
    """Calibri-style fonts with no `cmap` and glyph ids that are not a fixed offset from Unicode:
    the adapter matches outlines against Carlito. Uses tiny synthetic fonts and a stand-in
    reference folder, so it needs neither Carlito nor a real document.
    """

    def setUp(self) -> None:
        self.input_dir = tempfile.mkdtemp()
        self.output_dir = tempfile.mkdtemp()
        self.reference_dir = tempfile.mkdtemp()
        for directory in (self.input_dir, self.output_dir, self.reference_dir):
            self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        with open(os.path.join(self.reference_dir, "Carlito-Regular.ttf"), "wb") as handle:
            handle.write(
                build_shape_font(
                    ["triangle", "square", "bar"],
                    characters={
                        "triangle": ord("A"),
                        "square": ord("B"),
                        "bar": ord("C"),
                    },
                )
            )

    def _write_pdf(self, *, base_font: str = "/ABCDEF+Calibri", **font_entries) -> str:
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(400, 200))
        program = pdf.make_indirect(
            pikepdf.Stream(pdf, build_shape_font(["bar", "triangle", "square"]))
        )
        descriptor = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/FontDescriptor"),
                FontName=pikepdf.Name(base_font),
                FontFile2=program,
            )
        )
        descendant = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/CIDFontType2"),
            BaseFont=pikepdf.Name(base_font),
            CIDSystemInfo=pikepdf.Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
            CIDToGIDMap=pikepdf.Name(font_entries.get("cid_to_gid", "/Identity")),
            FontDescriptor=descriptor,
        )
        font = pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type0"),
            BaseFont=pikepdf.Name(base_font),
            Encoding=pikepdf.Name("/Identity-H"),
            DescendantFonts=pikepdf.Array([pdf.make_indirect(descendant)]),
        )
        page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pdf.make_indirect(font)))
        # Glyph ids 1-3 shown over and over: no constant offset turns these into English words.
        codes = "".join(f"{code:04X}" for code in [1, 2, 3, 1, 2, 3, 3, 2, 1, 2])
        content = f"BT /F1 12 Tf <{codes}> Tj ET".encode("ascii")
        page["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, content))
        path = os.path.join(self.input_dir, "document.pdf")
        pdf.save(path)
        return path

    def _repair(self, path: str, reference_dir: str | None = None) -> pikepdf.Object:
        with override_settings(FONT_REPAIR_REFERENCE_DIR=reference_dir or self.reference_dir):
            result = FontRepairPikePdfAdapter().repair(path, output_dir=self.output_dir)
        pdf = pikepdf.open(result)
        self.addCleanup(pdf.close)
        return pdf.pages[0].obj["/Resources"]["/Font"]["/F1"]

    def test_attaches_tounicode_matched_by_outline(self) -> None:
        font = self._repair(self._write_pdf())

        cmap = bytes(font["/ToUnicode"].read_bytes()).decode()
        for code, char in ((1, "C"), (2, "A"), (3, "B")):
            self.assertIn(f"<{code:04X}> <{ord(char):04X}>", cmap)

    def test_leaves_font_untouched_when_reference_fonts_are_missing(self) -> None:
        font = self._repair(self._write_pdf(), reference_dir=self.input_dir)

        self.assertNotIn("/ToUnicode", font)

    def test_leaves_font_untouched_when_not_calibri(self) -> None:
        font = self._repair(self._write_pdf(base_font="/ABCDEF+Arial"))

        self.assertNotIn("/ToUnicode", font)

    def test_leaves_font_untouched_when_cid_to_gid_map_is_not_identity(self) -> None:
        font = self._repair(self._write_pdf(cid_to_gid="/Other"))

        self.assertNotIn("/ToUnicode", font)


class AltTextTests(SimpleTestCase):
    @parameterized.expand(
        [
            ("nothing_at_all", {}),
            ("blank_description", {"text": "  "}),
            ("both", {"text": "a seal", "is_decorative": True}),
        ]
    )
    def test_refuses_anything_but_one_of_a_description_or_decorative(self, _name, fields) -> None:
        with self.assertRaises(ValueError):
            AltText(**fields)


class AltTextAdapterTests(SimpleTestCase):
    def setUp(self) -> None:
        self.input_dir = tempfile.mkdtemp()
        self.output_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.input_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.output_dir, ignore_errors=True)

    def _write_tagged_pdf(
        self,
        name: str = "document.pdf",
        *,
        image_sizes: tuple[tuple[int, int], ...] = (),
        extra_figures_without_image: int = 0,
        alt_indices: dict[int, str] | None = None,
        tagged: bool = True,
        figure_images: list[list[int]] | None = None,
        wrap_kid: Literal["mcid", "mcr", "child", "mcr_other_page", "mcr_form_stream"] = "mcid",
        content_style: Literal["inline", "named", "nested"] = "inline",
        extra_content: str = "",
        parent_tag: str = "Document",
        figure_extra: str = "",
        enclosing_tag: str = "",
    ) -> str:
        """Builds a one-page PDF with one embedded image per `image_sizes`, each drawn in
        its own marked content (`/MCID` = its index), then, unless `tagged=False`, a struct
        tree of `<Figure>` elements pointing at that content.

        `figure_images` lists, for each figure in struct-tree order, which images it draws
        (default: one figure per image, in order). `extra_figures_without_image` adds figures
        that point at nothing. `alt_indices` pre-populates `/Alt` on figures by index.
        `wrap_kid` is how a figure refers to its content: a bare "mcid", an "mcr"
        dictionary, a "child" struct element, or an mcr pointing at another page or at a
        form's own content. `content_style` is how the page marks that content: the MCID
        "inline", in a "named" property list, or in two "nested" sequences.
        `extra_content` is appended to the page's content stream. The figures sit under a
        `parent_tag` element. `figure_extra` is drawn inside each figure's marked content,
        and `enclosing_tag` wraps that content in another tagged sequence.

        Takes: the arguments above. Returns: the path of the saved PDF.
        """
        path = os.path.join(self.input_dir, name)
        pdf = pikepdf.new()
        pdf.add_blank_page(page_size=(300, 300))
        pdf.add_blank_page(page_size=(300, 300))
        page = pdf.pages[0]

        if figure_images is None:
            figure_images = [[i] for i in range(len(image_sizes))]
        figure_images = figure_images + [[]] * extra_figures_without_image
        # An image belongs to the marked content of the first figure that lists it, so a
        # figure listing two images gets both inside one MCID.
        mcid_of_figure = {n: n for n, images in enumerate(figure_images) if images}
        owner = {i: n for n, images in enumerate(figure_images) for i in images}

        xobjects = pikepdf.Dictionary()
        for i, (w, h) in enumerate(image_sizes):
            xobjects[f"/Im{i}"] = pdf.make_stream(
                bytes((i * 60, 0, 0)) * (w * h),
                Type=pikepdf.Name.XObject,
                Subtype=pikepdf.Name.Image,
                Width=w,
                Height=h,
                ColorSpace=pikepdf.Name.DeviceRGB,
                BitsPerComponent=8,
            )
        content = [
            f"q 50 0 0 50 0 0 cm /Im{i} Do Q" for i in range(len(image_sizes)) if i not in owner
        ]
        properties = pikepdf.Dictionary()
        for n, mcid in mcid_of_figure.items():
            draws = " ".join(f"q 100 0 0 100 10 10 cm /Im{i} Do Q" for i in figure_images[n])
            marks = f"<</MCID {mcid}>>"
            if content_style == "named":
                properties[f"/P{mcid}"] = pikepdf.Dictionary(MCID=mcid)
                marks = f"/P{mcid}"
            if content_style == "nested":
                draws = f"/Span {marks} BDC {draws} EMC"
            sequence = f"/Figure {marks} BDC {draws} {figure_extra} EMC"
            if enclosing_tag:
                sequence = f"/{enclosing_tag} <</MCID 99>> BDC {sequence} EMC"
            content.append(sequence)
        content.append(extra_content)
        page.obj.Resources = pikepdf.Dictionary(XObject=xobjects, Properties=properties)
        page.obj.Contents = pdf.make_stream("\n".join(content).encode())

        if tagged:
            alt_indices = alt_indices or {}
            elements = []
            for n in range(len(figure_images)):
                elem = pikepdf.Dictionary(S=pikepdf.Name.Figure, Pg=page.obj)
                if n in mcid_of_figure:
                    mcr = pikepdf.Dictionary(Type=pikepdf.Name.MCR, MCID=mcid_of_figure[n])
                    if wrap_kid == "mcid":
                        elem.K = mcid_of_figure[n]
                    elif wrap_kid == "mcr":
                        elem.K = mcr
                    elif wrap_kid == "child":
                        elem.K = pikepdf.Dictionary(S=pikepdf.Name.Span, K=mcid_of_figure[n])
                    elif wrap_kid == "mcr_other_page":
                        mcr.Pg = pdf.pages[1].obj
                        elem.K = mcr
                    else:
                        mcr.Stm = pdf.make_stream(b"")
                        elem.K = mcr
                if n in alt_indices:
                    elem.Alt = pikepdf.String(alt_indices[n])
                elements.append(pdf.make_indirect(elem))
            parent = pdf.make_indirect(
                pikepdf.Dictionary(S=pikepdf.Name(f"/{parent_tag}"), K=pikepdf.Array(elements))
            )
            for elem in elements:
                elem.P = parent
            owners = pikepdf.Array(
                [elements[n] if n in mcid_of_figure else None for n in range(len(elements))]
            )
            page.obj.StructParents = 0
            pdf.Root.StructTreeRoot = pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name.StructTreeRoot,
                    K=parent,
                    ParentTree=pikepdf.Dictionary(Nums=pikepdf.Array([0, owners])),
                )
            )

        pdf.save(path)
        pdf.close()
        return path

    @staticmethod
    def _image_size(candidate: FigureCandidate) -> tuple[int, int]:
        """Takes: a candidate. Returns: the pixel size of the image it would send."""
        with Image.open(io.BytesIO(candidate.image_bytes)) as image:
            return image.size

    @staticmethod
    def _recompress_first_image_as_jpx(path: str, size: tuple[int, int]) -> None:
        """Takes: a PDF from `_write_tagged_pdf` and its first image's size. Rewrites that
        image as JPEG 2000, a format Claude can't read.
        """
        jpx = io.BytesIO()
        Image.new("RGB", size, color=(200, 0, 0)).save(jpx, format="JPEG2000")
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            pdf.pages[0].resources.XObject.Im0.write(jpx.getvalue(), filter=pikepdf.Name.JPXDecode)
            pdf.save(path)

    @parameterized.expand([("mcid",), ("mcr",), ("child",)])
    def test_collect_figures_sends_the_image_each_figure_draws(self, wrap_kid) -> None:
        # Figures listed in the opposite order to the page's images.
        path = self._write_tagged_pdf(
            image_sizes=((200, 150), (300, 100)), figure_images=[[1], [0]], wrap_kid=wrap_kid
        )

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual([self._image_size(c) for c in candidates], [(300, 100), (200, 150)])

    @parameterized.expand([("named",), ("nested",)])
    def test_collect_figures_finds_the_image_however_the_content_is_marked(
        self, content_style
    ) -> None:
        path = self._write_tagged_pdf(
            image_sizes=((200, 150), (300, 100)),
            figure_images=[[1]],
            content_style=content_style,
        )

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual([self._image_size(c) for c in candidates], [(300, 100)])

    def test_collect_figures_renders_a_page_whose_content_cannot_be_read(self) -> None:
        path = self._write_tagged_pdf(
            image_sizes=((200, 150),), extra_content="/Span <</MCID 0>> BDC Do EMC"
        )

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual([self._image_size(c) for c in candidates], [(500, 500)])

    def test_collect_figures_renders_the_page_for_an_image_with_no_size(self) -> None:
        path = self._write_tagged_pdf(image_sizes=((200, 150),))
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            del pdf.pages[0].resources.XObject.Im0.Width
            pdf.save(path)

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual([self._image_size(c) for c in candidates], [(500, 500)])

    def test_collect_figures_ignores_page_images_that_are_not_figures(self) -> None:
        # Image 0 is page decoration that no figure points at.
        path = self._write_tagged_pdf(image_sizes=((200, 150), (300, 100)), figure_images=[[1]])

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual([self._image_size(c) for c in candidates], [(300, 100)])

    def test_collect_figures_keeps_images_in_place_after_a_described_figure(self) -> None:
        path = self._write_tagged_pdf(
            image_sizes=((200, 150), (300, 100)), alt_indices={0: "already described"}
        )

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual([self._image_size(c) for c in candidates], [(300, 100)])

    @parameterized.expand(
        [
            ("two_images", [[0, 1]], "mcid"),
            ("content_on_another_page", [[0]], "mcr_other_page"),
            ("content_in_a_form", [[0]], "mcr_form_stream"),
        ]
    )
    def test_collect_figures_renders_the_page_when_no_single_image_is_the_figure(
        self, _name, figure_images, wrap_kid
    ) -> None:
        path = self._write_tagged_pdf(
            image_sizes=((200, 150), (300, 100)), figure_images=figure_images, wrap_kid=wrap_kid
        )

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        # A 300pt page rendered at 120 dpi.
        self.assertEqual([self._image_size(c) for c in candidates], [(500, 500)])
        self.assertTrue(candidates[0].is_page_render)

    def test_collect_figures_returns_candidate_with_extracted_image(self) -> None:
        path = self._write_tagged_pdf(image_sizes=[(200, 200)])

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate.ref, (0, 0))
        self.assertEqual(candidate.page_number, 1)
        self.assertTrue(candidate.image_bytes)
        self.assertIn(candidate.media_type, ("image/png", "image/jpeg"))

    @parameterized.expand([("small", (300, 100), (300, 100)), ("huge", (4000, 2000), (1568, 784))])
    def test_collect_figures_converts_a_format_claude_cannot_read(
        self, _name, size, sent_size
    ) -> None:
        path = self._write_tagged_pdf(image_sizes=(size,))
        self._recompress_first_image_as_jpx(path, size)

        candidate = AltTextPikePdfAdapter().collect_figures(path)[0]

        self.assertEqual(candidate.media_type, "image/jpeg")
        self.assertEqual(self._image_size(candidate), sent_size)

    @patch.object(AltTextPikePdfAdapter, "MAX_CONVERTED_SOURCE_AREA_PX", 100)
    def test_collect_figures_renders_the_page_instead_of_converting_an_enormous_image(
        self,
    ) -> None:
        path = self._write_tagged_pdf(image_sizes=((300, 100),))
        self._recompress_first_image_as_jpx(path, (300, 100))

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual([self._image_size(c) for c in candidates], [(500, 500)])

    def test_collect_figures_shows_a_transparent_image_as_the_page_does(self) -> None:
        # All black, with the shape held only in the soft mask: without it, a black square.
        path = self._write_tagged_pdf(image_sizes=((100, 100),))
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            image = pdf.pages[0].resources.XObject.Im0
            image.write(bytes(100 * 100 * 3))
            image.SMask = pdf.make_stream(
                bytes(50 * 100) + bytes((255,)) * (50 * 100),
                Type=pikepdf.Name.XObject,
                Subtype=pikepdf.Name.Image,
                Width=100,
                Height=100,
                ColorSpace=pikepdf.Name.DeviceGray,
                BitsPerComponent=8,
            )
            pdf.save(path)

        candidate = AltTextPikePdfAdapter().collect_figures(path)[0]

        with Image.open(io.BytesIO(candidate.image_bytes)) as sent:
            top, bottom = sent.convert("L").getpixel((50, 10)), sent.convert("L").getpixel((50, 90))
        self.assertGreater(top, 240)
        self.assertLess(bottom, 15)
        self.assertFalse(candidate.is_page_render)

    @patch.object(AltTextPikePdfAdapter, "MAX_CONVERTED_SOURCE_AREA_PX", 200)
    def test_collect_figures_applies_the_size_limit_to_a_soft_mask_too(self) -> None:
        path = self._write_tagged_pdf(image_sizes=((10, 10),))
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            pdf.pages[0].resources.XObject.Im0.SMask = pdf.make_stream(
                bytes(100 * 100),
                Type=pikepdf.Name.XObject,
                Subtype=pikepdf.Name.Image,
                Width=100,
                Height=100,
                ColorSpace=pikepdf.Name.DeviceGray,
                BitsPerComponent=8,
            )
            pdf.save(path)

        candidate = AltTextPikePdfAdapter().collect_figures(path)[0]

        self.assertTrue(candidate.is_page_render)

    def test_collect_figures_visits_an_element_listed_twice_only_once(self) -> None:
        # Listed twice at every level, a damaged tree doubles the walk each time down.
        path = self._write_tagged_pdf(image_sizes=((10, 10),))
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            parent = pdf.Root.StructTreeRoot.K
            parent.K.append(parent.K[0])
            pdf.save(path)

        self.assertEqual(len(AltTextPikePdfAdapter().collect_figures(path)), 1)

    def test_collect_figures_reads_a_child_listed_twice_only_once(self) -> None:
        path = self._write_tagged_pdf(image_sizes=((10, 20),), wrap_kid="child")
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            figure = pdf.Root.StructTreeRoot.K.K[0]
            child = pdf.make_indirect(figure.K)
            figure.K = pikepdf.Array([child, child])
            pdf.save(path)

        candidate = AltTextPikePdfAdapter().collect_figures(path)[0]

        self.assertFalse(candidate.is_page_render)

    def test_collect_figures_walks_a_shared_list_of_children_only_once(self) -> None:
        # The elements in the list have no id of their own, so the list has to be remembered.
        path = self._write_tagged_pdf(image_sizes=((10, 10),))
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            figure = pikepdf.Dictionary(S=pikepdf.Name.Figure, Pg=pdf.pages[0].obj, K=0)
            shared = pdf.make_indirect(pikepdf.Array([figure]))
            pdf.Root.StructTreeRoot.K = pikepdf.Array(
                [
                    pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.Sect, K=shared))
                    for _ in range(2)
                ]
            )
            pdf.save(path)

        self.assertEqual(len(AltTextPikePdfAdapter().collect_figures(path)), 1)

    def test_collect_figures_reads_a_shared_list_under_one_figure_only_once(self) -> None:
        path = self._write_tagged_pdf(image_sizes=((10, 20),))
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            figure = pdf.Root.StructTreeRoot.K.K[0]
            shared = pdf.make_indirect(pikepdf.Array([0]))
            figure.K = pikepdf.Array(
                [pikepdf.Dictionary(S=pikepdf.Name.Span, K=shared) for _ in range(2)]
            )
            pdf.save(path)

        candidate = AltTextPikePdfAdapter().collect_figures(path)[0]

        self.assertFalse(candidate.is_page_render)

    def test_write_alt_text_removes_nothing_from_a_tree_that_shares_an_element(self) -> None:
        path = self._write_tagged_pdf(image_sizes=((10, 10),))
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            parent = pdf.Root.StructTreeRoot.K
            figure = parent.K[0]
            other = pdf.make_indirect(
                pikepdf.Dictionary(S=pikepdf.Name.Sect, K=pikepdf.Array([figure]))
            )
            pdf.Root.StructTreeRoot.K = pikepdf.Array([parent, other])
            pdf.save(path)

        result = AltTextPikePdfAdapter().write_alt_text(
            path, output_dir=self.output_dir, alt_by_ref={(0, 0): AltText(is_decorative=True)}
        )

        with pikepdf.open(result) as pdf:
            self.assertEqual(len(pdf.Root.StructTreeRoot.K[0].K), 1)
            self.assertNotIn(b"/Artifact", pdf.pages[0].Contents.read_bytes())

    def test_collect_figures_leaves_an_image_of_text_that_has_its_text(self) -> None:
        path = self._write_tagged_pdf(image_sizes=((10, 10),))
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            pdf.Root.StructTreeRoot.K.K[0].ActualText = pikepdf.String("42")
            pdf.save(path)

        self.assertEqual(AltTextPikePdfAdapter().collect_figures(path), [])

    def test_collect_figures_skips_figures_that_already_have_alt(self) -> None:
        path = self._write_tagged_pdf(
            image_sizes=[(200, 200), (200, 200)], alt_indices={0: "already described"}
        )

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        # Only one candidate — the other Figure was filtered out before enumeration, same
        # as v1, so the surviving one is fig_n 0 within the *filtered* list, not its
        # original struct-tree position.
        self.assertEqual([c.ref for c in candidates], [(0, 0)])

    def test_collect_figures_treats_opendataloader_placeholder_alt_as_missing(self) -> None:
        # OpenDataLoader stamps "image " + counter on every Figure by default (see the
        # `marked_content._PLACEHOLDER_ALT` comment) — this must NOT be
        # mistaken for a real description, or every real document would get skipped.
        path = self._write_tagged_pdf(
            image_sizes=[(200, 200), (200, 200)],
            alt_indices={0: "image 1", 1: "a real hand-written description"},
        )

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual([c.ref for c in candidates], [(0, 0)])

    def test_collect_figures_returns_empty_list_when_no_struct_tree_root(self) -> None:
        path = self._write_tagged_pdf(image_sizes=[(200, 200)], tagged=False)

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual(candidates, [])

    def test_collect_figures_sends_tiny_images_too(self) -> None:
        # Claude decides what is decorative: a tiny image can be a ticked checkbox.
        path = self._write_tagged_pdf(image_sizes=((10, 10),))

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual([self._image_size(c) for c in candidates], [(10, 10)])

    def test_collect_figures_falls_back_to_full_page_render_when_no_matching_image(self) -> None:
        path = self._write_tagged_pdf(image_sizes=[(200, 200)], extra_figures_without_image=1)

        candidates = AltTextPikePdfAdapter().collect_figures(path)

        self.assertEqual(len(candidates), 2)
        fallback = candidates[1]
        self.assertEqual(fallback.ref, (0, 1))
        self.assertEqual(fallback.media_type, "image/png")
        self.assertTrue(fallback.image_bytes)

    def test_write_alt_text_writes_output_under_input_basename(self) -> None:
        path = self._write_tagged_pdf(image_sizes=[(200, 200)])

        result = AltTextPikePdfAdapter().write_alt_text(
            path, output_dir=self.output_dir, alt_by_ref={(0, 0): AltText("a red square")}
        )

        self.assertEqual(result, os.path.join(self.output_dir, "document.pdf"))

    @staticmethod
    def _tagging(path: str) -> tuple[list[str], list[str], list[bool]]:
        """Takes: a PDF from `_write_tagged_pdf`. Returns: each remaining figure's `/Alt`,
        the page's marked-content operators, and whether each MCID still has an owner.
        """
        with pikepdf.open(path) as pdf:
            tree = pdf.Root.StructTreeRoot
            figures = [str(figure.get("/Alt", "")) for figure in tree.K.K]
            marks = [
                f"{instruction.operands[0]} {instruction.operator}"
                for instruction in pikepdf.parse_content_stream(pdf.pages[0])
                if str(instruction.operator) in ("BDC", "BMC")
            ]
            owned = [owner is not None for owner in tree.ParentTree.Nums[1]]
        return figures, marks, owned

    @parameterized.expand([("mcid",), ("mcr",)])
    def test_write_alt_text_marks_a_decorative_figure_as_an_artifact(self, wrap_kid) -> None:
        path = self._write_tagged_pdf(image_sizes=((200, 200), (10, 10)), wrap_kid=wrap_kid)

        result = AltTextPikePdfAdapter().write_alt_text(
            path,
            output_dir=self.output_dir,
            alt_by_ref={(0, 0): AltText("a red square"), (0, 1): AltText(is_decorative=True)},
        )

        self.assertEqual(
            self._tagging(result),
            (["a red square"], ["/Figure BDC", "/Artifact BMC"], [True, False]),
        )

    @parameterized.expand(
        [
            ("parent_does_not_list_it",),
            ("another_element_shares_its_content",),
            ("parent_tree_is_too_short",),
            ("parent_tree_names_someone_else",),
            ("page_closes_more_than_it_opens",),
            ("page_has_no_parent_tree_entry",),
        ]
    )
    def test_write_alt_text_leaves_a_figure_alone_when_the_file_is_damaged(self, damage) -> None:
        path = self._write_tagged_pdf(image_sizes=((200, 200), (10, 10)))
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            tree = pdf.Root.StructTreeRoot
            described, tiny = tree.K.K[0], tree.K.K[1]
            if damage == "parent_does_not_list_it":
                tiny.P = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.Sect))
            elif damage == "another_element_shares_its_content":
                described.K = pikepdf.Array([0, 1])
            elif damage == "parent_tree_is_too_short":
                tree.ParentTree.Nums[1] = pikepdf.Array([described])
            elif damage == "page_has_no_parent_tree_entry":
                del pdf.pages[0].obj.StructParents
            elif damage == "parent_tree_names_someone_else":
                tree.ParentTree.Nums[1] = pikepdf.Array([described, described])
            elif damage == "page_closes_more_than_it_opens":
                page = pdf.pages[0]
                page.obj.Contents = pdf.make_stream(b"EMC " + page.obj.Contents.read_bytes())
            else:
                self.fail(f"unknown damage: {damage}")
            pdf.save(path)

        result = AltTextPikePdfAdapter().write_alt_text(
            path,
            output_dir=self.output_dir,
            alt_by_ref={(0, 0): AltText("a red square"), (0, 1): AltText(is_decorative=True)},
        )

        with pikepdf.open(result) as pdf:
            figures = pdf.Root.StructTreeRoot.K.K
            self.assertEqual(str(figures[0].Alt), "a red square")
            self.assertEqual(len(figures), 2)
            self.assertNotIn(b"/Artifact", pdf.pages[0].obj.Contents.read_bytes())

    def test_write_alt_text_leaves_a_figure_with_no_answer_as_it_was(self) -> None:
        path = self._write_tagged_pdf(image_sizes=((200, 200),), alt_indices={0: "image 1"})

        result = AltTextPikePdfAdapter().write_alt_text(
            path, output_dir=self.output_dir, alt_by_ref={}
        )

        self.assertEqual(self._tagging(result), (["image 1"], ["/Figure BDC"], [True]))

    @parameterized.expand(
        [
            ("inside_a_link", {"parent_tag": "Link"}),
            ("inside_other_tagged_content", {"enclosing_tag": "P"}),
            ("also_draws_text", {"figure_extra": "BT (Total) Tj ET"}),
            ("also_draws_a_shape", {"figure_extra": "0 0 10 10 re f"}),
            ("holds_a_nested_sequence", {"figure_extra": "/Span <</MCID 7>> BDC EMC"}),
            ("draws_two_images", {"figure_images": [[0, 1]]}),
            ("is_a_child_element", {"wrap_kid": "child"}),
        ]
    )
    def test_write_alt_text_keeps_the_tag_when_removing_it_might_hide_something(
        self, _name, options
    ) -> None:
        path = self._write_tagged_pdf(image_sizes=((10, 10), (10, 10)), **options)

        result = AltTextPikePdfAdapter().write_alt_text(
            path, output_dir=self.output_dir, alt_by_ref={(0, 0): AltText(is_decorative=True)}
        )

        figures, marks, _ = self._tagging(result)
        self.assertTrue(figures)
        self.assertNotIn("/Artifact BMC", marks)

    def test_collect_figures_raises_adapter_error_for_unopenable_pdf(self) -> None:
        bad_path = os.path.join(self.input_dir, "not-a-pdf.pdf")
        with open(bad_path, "w") as f:
            f.write("not a pdf")

        with self.assertRaises(AdapterError):
            AltTextPikePdfAdapter().collect_figures(bad_path)

    def test_write_alt_text_raises_adapter_error_for_unopenable_pdf(self) -> None:
        bad_path = os.path.join(self.input_dir, "not-a-pdf.pdf")
        with open(bad_path, "w") as f:
            f.write("not a pdf")

        with self.assertRaises(AdapterError):
            AltTextPikePdfAdapter().write_alt_text(
                bad_path, output_dir=self.output_dir, alt_by_ref={}
            )


class ClaudeVisionClientTests(SimpleTestCase):
    # Not autospec'd: anthropic.Anthropic exposes `.messages` as a `cached_property`, which
    # autospec can only introspect as an opaque property (not the `Messages` resource type
    # it actually returns), so an autospec'd mock has no `.messages.create` to configure.
    @patch("remediation.adapters.alt_text.claude_vision.anthropic.Anthropic")
    def test_describe_returns_stripped_text_from_response(self, mock_anthropic_cls) -> None:
        mock_anthropic_cls.return_value.messages.create.return_value = (
            ClaudeReplyFactory.describing("  A red square.  ")
        )

        result = ClaudeVisionClient(api_key="test-key").describe(
            b"fake-bytes", media_type="image/png"
        )

        self.assertEqual(result, AltText("A red square."))

    @patch("remediation.adapters.alt_text.claude_vision.anthropic.Anthropic")
    def test_describe_reads_the_text_block_after_a_thinking_block(self, mock_anthropic_cls) -> None:
        mock_anthropic_cls.return_value.messages.create.return_value = ClaudeReplyFactory(
            content=[
                SimpleNamespace(type="thinking", thinking="Looking at the image."),
                *ClaudeReplyFactory.describing("A red square.").content,
            ]
        )

        result = ClaudeVisionClient(api_key="test-key").describe(
            b"fake-bytes", media_type="image/png"
        )

        self.assertEqual(result, AltText("A red square."))

    @parameterized.expand(
        [
            ("only_thinking", [SimpleNamespace(type="thinking", thinking="Hm.")], "max_tokens"),
            ("blank_text", [SimpleNamespace(type="text", text="  ")], "end_turn"),
            ("not_json", [SimpleNamespace(type="text", text="A red square.")], "end_turn"),
            ("not_an_object", [SimpleNamespace(type="text", text="[]")], "end_turn"),
            ("fields_missing", [SimpleNamespace(type="text", text="{}")], "end_turn"),
            ("blank_description", ClaudeReplyFactory.describing("  ").content, "end_turn"),
            # A database cannot store either character, which would fail every figure.
            ("null_character", ClaudeReplyFactory.describing("a\x00seal").content, "end_turn"),
            ("half_a_character", ClaudeReplyFactory.describing("a\ud800seal").content, "end_turn"),
            # Truthy, but not a yes: it must not hide the image.
            (
                "decorative_as_text",
                ClaudeReplyFactory.describing("", is_decorative="false").content,
                "end_turn",
            ),
            ("no_blocks", [], "refusal"),
            ("cut_off", [SimpleNamespace(type="text", text="A bar chart of")], "max_tokens"),
            ("refused_part_way", [SimpleNamespace(type="text", text="A photo of")], "refusal"),
        ]
    )
    @patch("remediation.adapters.alt_text.claude_vision.anthropic.Anthropic")
    def test_describe_raises_no_description_error_without_a_complete_description(
        self, _name, content, stop_reason, mock_anthropic_cls
    ) -> None:
        mock_anthropic_cls.return_value.messages.create.return_value = ClaudeReplyFactory(
            content=content, stop_reason=stop_reason
        )

        with self.assertRaisesMessage(NoDescriptionError, stop_reason):
            ClaudeVisionClient(api_key="test-key").describe(b"fake-bytes", media_type="image/png")

    @parameterized.expand([("no_description", ""), ("a_description_too", "A blue rule.")])
    @patch("remediation.adapters.alt_text.claude_vision.anthropic.Anthropic")
    def test_describe_marks_a_decorative_image_as_decorative(
        self, _name, description, mock_anthropic_cls
    ) -> None:
        mock_anthropic_cls.return_value.messages.create.return_value = (
            ClaudeReplyFactory.describing(description, is_decorative=True)
        )

        result = ClaudeVisionClient(api_key="test-key").describe(
            b"fake-bytes", media_type="image/png"
        )

        self.assertEqual(result, AltText(is_decorative=True))

    @patch("remediation.adapters.alt_text.claude_vision.anthropic.Anthropic")
    def test_describe_does_not_take_the_word_decorative_as_the_answer(
        self, mock_anthropic_cls
    ) -> None:
        mock_anthropic_cls.return_value.messages.create.return_value = (
            ClaudeReplyFactory.describing("Decorative image")
        )

        result = ClaudeVisionClient(api_key="test-key").describe(
            b"fake-bytes", media_type="image/png"
        )

        self.assertEqual(result, AltText("Decorative image"))

    def test_the_faked_reply_has_the_fields_that_are_asked_for(self) -> None:
        reply = json.loads(ClaudeReplyFactory().content[0].text)

        self.assertEqual(set(reply), set(REPLY_SCHEMA["required"]))

    def test_version_changes_with_the_shape_of_the_reply(self) -> None:
        before = ClaudeVisionClient(api_key="test-key").version

        with patch("remediation.adapters.alt_text.claude_vision.REPLY_SCHEMA", {}):
            after = ClaudeVisionClient(api_key="test-key").version

        self.assertNotEqual(before, after)

    def test_version_changes_with_the_prompt_wording(self) -> None:
        before = ClaudeVisionClient(api_key="test-key").version

        with patch("remediation.adapters.alt_text.claude_vision.PROMPT", "new wording"):
            after = ClaudeVisionClient(api_key="test-key").version

        self.assertNotEqual(before, after)

    @patch("remediation.adapters.alt_text.claude_vision.anthropic.Anthropic")
    def test_describe_sends_only_the_image_and_the_instructions(self, mock_anthropic_cls) -> None:
        mock_client = mock_anthropic_cls.return_value
        mock_client.messages.create.return_value = ClaudeReplyFactory()

        ClaudeVisionClient(api_key="test-key", model="claude-sonnet-5").describe(
            b"fake-bytes", media_type="image/png"
        )

        _, kwargs = mock_client.messages.create.call_args
        self.assertEqual(kwargs["model"], "claude-sonnet-5")
        content = kwargs["messages"][0]["content"]
        self.assertEqual(content[0]["source"]["media_type"], "image/png")
        self.assertEqual(content[1], {"type": "text", "text": PROMPT})
        self.assertEqual(
            kwargs["output_config"],
            {"format": {"type": "json_schema", "schema": REPLY_SCHEMA}},
        )

    def test_describe_raises_adapter_error_when_api_key_missing(self) -> None:
        with self.assertRaises(AdapterError):
            ClaudeVisionClient(api_key="").describe(b"fake-bytes", media_type="image/png")

    @patch("remediation.adapters.alt_text.claude_vision.anthropic.Anthropic")
    def test_describe_raises_adapter_error_on_api_failure(self, mock_anthropic_cls) -> None:
        mock_anthropic_cls.return_value.messages.create.side_effect = Exception("rate limited")

        with self.assertRaises(AdapterError):
            ClaudeVisionClient(api_key="test-key").describe(b"fake-bytes", media_type="image/png")

    def test_uses_default_model_when_not_specified(self) -> None:
        client = ClaudeVisionClient(api_key="test-key")

        self.assertEqual(client.model, "claude-sonnet-5")


class ContentCheckPikePdfAdapterTests(SimpleTestCase):
    def setUp(self) -> None:
        self.input_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.input_dir, ignore_errors=True)

    def _write_pdf(self, link_texts: list[str]) -> str:
        path = os.path.join(self.input_dir, "links.pdf")
        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(200, 200))
        page.obj.Annots = pikepdf.Array(
            [
                pdf.make_indirect(
                    pikepdf.Dictionary(
                        Type=pikepdf.Name("/Annot"),
                        Subtype=pikepdf.Name("/Link"),
                        Rect=[0, 0, 10, 10],
                        Contents=text,
                    )
                )
                for text in link_texts
            ]
        )
        pdf.save(path)
        return path

    @parameterized.expand(
        [
            ("vague", ["click here"], 1),
            ("other_case_and_spaces", ["  Read More "], 1),
            ("two_vague_links_make_one_item", ["here", "more"], 1),
            ("descriptive", ["Board meeting minutes"], 0),
            ("no_links", [], 0),
        ]
    )
    def test_check_lists_vague_link_text(
        self, _name: str, link_texts: list[str], expected_items: int
    ) -> None:
        path = self._write_pdf(link_texts)

        self.assertEqual(len(ContentCheckPikePdfAdapter().check(path)), expected_items)

    def _write_figures_pdf(self, figures: list[tuple[int, dict[str, str]]]) -> str:
        """Takes: each figure's page number and its text entries. Returns: the path of a PDF
        tagged with those figures.
        """
        path = os.path.join(self.input_dir, "figures.pdf")
        pdf = pikepdf.new()
        for _ in range(3):
            pdf.add_blank_page(page_size=(200, 200))
        elements = []
        for page_number, entries in figures:
            element = pikepdf.Dictionary(S=pikepdf.Name.Figure, Pg=pdf.pages[page_number - 1].obj)
            for key, value in entries.items():
                element[f"/{key}"] = pikepdf.String(value)
            elements.append(pdf.make_indirect(element))
        pdf.Root.StructTreeRoot = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot, K=pikepdf.Array(elements))
        )
        pdf.save(path)
        return path

    def test_check_lists_figures_that_still_have_no_description(self) -> None:
        path = self._write_figures_pdf(
            [(3, {}), (1, {"Alt": "image 4"}), (1, {"Alt": "  "}), (2, {"Alt": "City seal"})]
        )

        self.assertEqual(
            ContentCheckPikePdfAdapter().check(path),
            ["Images with no description: add alt text to 3, on page(s) 1, 3"],
        )

    def test_check_lists_a_figure_whose_page_cannot_be_told(self) -> None:
        path = self._write_figures_pdf([(1, {})])
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            del pdf.Root.StructTreeRoot.K[0].Pg
            pdf.save(path)

        self.assertEqual(
            ContentCheckPikePdfAdapter().check(path),
            ["Images with no description: add alt text to 1, on page(s) unknown"],
        )

    def test_check_does_not_accept_blank_actual_text(self) -> None:
        path = self._write_figures_pdf([(2, {"ActualText": " "})])

        self.assertEqual(len(ContentCheckPikePdfAdapter().check(path)), 1)

    @parameterized.expand([("alt", {"Alt": "City seal"}), ("actual_text", {"ActualText": "42"})])
    def test_check_accepts_a_figure_described_by(self, _name, entries) -> None:
        path = self._write_figures_pdf([(1, entries)])

        self.assertEqual(ContentCheckPikePdfAdapter().check(path), [])

    def test_check_raises_for_unopenable_pdf(self) -> None:
        bad_path = os.path.join(self.input_dir, "not-a-pdf.pdf")
        with open(bad_path, "w") as f:
            f.write("not a pdf")

        with self.assertRaises(AdapterError):
            ContentCheckPikePdfAdapter().check(bad_path)


class TesseractAdapterTests(SimpleTestCase):
    """Runs the real Tesseract, on pages made here."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.input = Path(directory.name) / "scan.pdf"
        self.output_dir = os.path.join(directory.name, "out")
        os.makedirs(self.output_dir)

    def _turn(self) -> TurnResult | None:
        return TesseractAdapter().turn_upright(str(self.input), output_dir=self.output_dir)

    @parameterized.expand(
        [
            ("sideways_left", 90, 0, 90),
            ("upside_down", 180, 0, 180),
            ("sideways_right", 270, 0, 270),
            ("wrong_rotate_flag", 0, 90, 0),
            ("turned_picture_and_flag", 90, 180, 90),
        ]
    )
    def test_turns_a_scanned_page_upright(self, _name, turned, rotate_flag, expected) -> None:
        make_scan_pdf(self.input, turned=turned, rotate_flag=rotate_flag)

        result = self._turn()

        assert result is not None
        self.assertEqual(result.page_numbers, [1])
        self.assertEqual(os.path.basename(result.output_path), "scan.pdf")
        with fitz.open(result.output_path) as doc:
            self.assertEqual(doc[0].rotation, expected)

    @parameterized.expand(
        [("already_upright", 0, 0), ("upright_because_of_its_rotate_flag", 90, 90)]
    )
    def test_leaves_an_upright_scan_alone(self, _name, turned, rotate_flag) -> None:
        make_scan_pdf(self.input, turned=turned, rotate_flag=rotate_flag)

        self.assertIsNone(self._turn())
        self.assertEqual(os.listdir(self.output_dir), [])

    def test_leaves_a_picture_with_nothing_to_read_alone(self) -> None:
        make_scan_pdf(self.input, words=False)

        self.assertIsNone(self._turn())

    @patch("pytesseract.image_to_osd", autospec=True, spec_set=True)
    def test_does_not_check_a_page_that_has_text(self, image_to_osd) -> None:
        with fitz.open() as doc:
            doc.new_page().insert_text((72, 72), "Real text")
            doc.save(self.input)

        self.assertIsNone(self._turn())
        image_to_osd.assert_not_called()

    @patch("pytesseract.image_to_osd", autospec=True, spec_set=True)
    def test_ignores_an_answer_it_is_not_sure_of(self, image_to_osd) -> None:
        image_to_osd.return_value = {"rotate": 180, "orientation_conf": 1.9}
        make_scan_pdf(self.input)

        self.assertIsNone(self._turn())

    @patch("pytesseract.image_to_osd", autospec=True, spec_set=True)
    def test_the_picture_of_a_huge_page_is_capped(self, image_to_osd) -> None:
        image_to_osd.return_value = {"rotate": 0, "orientation_conf": 9.0}
        dot = io.BytesIO()
        Image.new("L", (8, 8)).save(dot, format="PNG")
        with fitz.open() as doc:
            # Wide enough that a whole-number resolution would round down to none.
            page = doc.new_page(width=200_000, height=72)
            page.insert_image(page.rect, stream=dot.getvalue())
            doc.save(self.input)

        self._turn()

        picture = image_to_osd.call_args.args[0]
        self.assertLessEqual(max(picture.size), MAX_RENDER_SIDE_PIXELS)

    def test_a_missing_binary_is_an_error(self) -> None:
        make_scan_pdf(self.input)

        with (
            patch("pytesseract.pytesseract.tesseract_cmd", "no-such-tesseract"),
            self.assertRaises(AdapterError),
        ):
            self._turn()

    def test_missing_language_data_is_an_error(self) -> None:
        make_scan_pdf(self.input)

        with (
            # Sets a variable for the Tesseract process; not a settings read.
            patch.dict(os.environ, {"TESSDATA_PREFIX": self.output_dir}),  # noqa: TID251
            self.assertRaises(AdapterError),
        ):
            self._turn()

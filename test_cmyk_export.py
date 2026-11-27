#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for cmyk_export.py -- real TIFF/PDF output and the reports."""

from __future__ import annotations

import csv
import os
import shutil
import tempfile
import unittest
from unittest import mock

from lxml import etree
from PIL import Image

from inkex.tester import TestCase
from inkex.tester.inx import InxMixin

import cmyk_core as core
import cmyk_engine as engine
import cmyk_export

SVG = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="40mm"
     viewBox="0 0 40 40" version="1.1">
  <defs>
    <linearGradient id="grad">
      <stop offset="0" stop-color="#ff0000"/>
      <stop offset="1" stop-color="#0000ff"/>
    </linearGradient>
  </defs>
  <g inkscape:groupmode="layer" inkscape:label="Artwork"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape">
    <rect id="red" x="0" y="0" width="20" height="20" style="fill:#e4002b"/>
    <rect id="green" x="20" y="0" width="20" height="20" style="fill:#00ff00"/>
    <rect id="grad" x="0" y="20" width="20" height="20" style="fill:url(#grad)"/>
    <text id="copy" x="22" y="30" style="font-size:6px;fill:#000000">Ink</text>
  </g>
</svg>
"""


def have_profile() -> bool:
    return bool(core.find_cmyk_profiles(limit=1))


class ExportTests(InxMixin, TestCase):
    effect_class = cmyk_export.CmykExportExtension
    stderr_protect = False

    def setUp(self):
        super().setUp()
        if not have_profile():
            self.skipTest("No CMYK ICC profile installed")
        self.folder = tempfile.mkdtemp(prefix="crateink-export-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.infile = os.path.join(self.folder, "poster.svg")
        with open(self.infile, "w", encoding="utf-8") as handle:
            handle.write(SVG)

    def run_export(self, *extra):
        args = [
            "--folder=%s" % self.folder,
            "--basename=poster",
            "--dpi=100",
            "--open-folder=false",
        ]
        args.extend(extra)
        effect = self.assertEffect(self.infile, args=args)
        data = effect.test_output.getvalue()
        if not data:
            # Export-only runs leave the document untouched, so Inkscape gets
            # no output at all. Fall back to the input for document assertions.
            with open(self.infile, "rb") as handle:
                data = handle.read()
        return effect, etree.fromstring(data)

    # -- inx --------------------------------------------------------------- #

    def test_inx_is_schema_valid(self):
        self.assertInxSchemaValid(os.path.join(os.path.dirname(__file__), "cmyk_export.inx"))

    # -- TIFF -------------------------------------------------------------- #

    def test_tiff_is_real_cmyk_with_profile(self):
        _effect, _root = self.run_export("--tiff=true", "--pdf=false")
        path = os.path.join(self.folder, "poster_cmyk.tif")
        self.assertTrue(os.path.isfile(path), "no TIFF written")

        with Image.open(path) as image:
            self.assertEqual(image.mode, "CMYK")
            self.assertTrue(image.info.get("icc_profile"), "profile not embedded")
            # 40 mm at 100 dpi is 157 px; allow a rounding pixel either way.
            self.assertIn(image.size[0], (156, 157, 158))
            self.assertEqual(image.info.get("dpi"), (100.0, 100.0))

    def test_tiff_uses_the_requested_resolution(self):
        self.run_export("--tiff=true", "--pdf=false", "--dpi=300")
        with Image.open(os.path.join(self.folder, "poster_cmyk.tif")) as image:
            self.assertIn(image.size[0], (472, 473, 474))

    # -- PDF --------------------------------------------------------------- #

    def test_flattened_pdf_is_devicacmyk(self):
        self.run_export("--tiff=false", "--pdf=true", "--pdf-mode=flattened")
        path = os.path.join(self.folder, "poster_cmyk-flattened.pdf")
        self.assertTrue(os.path.isfile(path), "no PDF written")
        markers = core.pdf_colour_spaces(path)
        self.assertGreaterEqual(markers["/DeviceCMYK"], 1)
        self.assertEqual(markers["/DeviceRGB"], 0)

    def test_vector_mode_without_engine_aborts(self):
        with mock.patch.object(cmyk_export.engine, "find_ghostscript", return_value=None):
            with mock.patch.object(cmyk_export.engine, "install_ghostscript", return_value=None):
                with self.assertRaises(SystemExit):
                    self.run_export(
                        "--tiff=false",
                        "--pdf=true",
                        "--pdf-mode=vector",
                        "--install-engine=false",
                    )

    def test_auto_mode_falls_back_to_flattened(self):
        with mock.patch.object(cmyk_export.engine, "find_ghostscript", return_value=None):
            with mock.patch.object(cmyk_export.engine, "install_ghostscript", return_value=None):
                self.run_export(
                    "--tiff=false", "--pdf=true", "--pdf-mode=auto", "--install-engine=false"
                )
        self.assertTrue(
            os.path.isfile(os.path.join(self.folder, "poster_cmyk-flattened.pdf"))
        )

    def test_vector_pdf_when_an_engine_is_available(self):
        found = engine.find_ghostscript()
        if not found:
            self.skipTest("No Ghostscript on this machine")
        self.run_export("--tiff=false", "--pdf=true", "--pdf-mode=vector")
        path = os.path.join(self.folder, "poster_cmyk.pdf")
        self.assertTrue(os.path.isfile(path), "no vector PDF written")
        markers = core.pdf_colour_spaces(path)
        self.assertGreaterEqual(markers["/DeviceCMYK"], 1)
        self.assertEqual(markers["/DeviceRGB"], 0)
        with open(path, "rb") as handle:
            blob = handle.read()
        self.assertIn(b"/Font", blob, "text was rasterised in the vector PDF")

    def test_pdfx_output_intent_is_embedded(self):
        found = engine.find_ghostscript()
        if not found:
            self.skipTest("No Ghostscript on this machine")
        self.run_export(
            "--tiff=false", "--pdf=true", "--pdf-mode=vector", "--pdf-x=true"
        )
        path = os.path.join(self.folder, "poster_cmyk.pdf")
        with open(path, "rb") as handle:
            blob = handle.read()
        self.assertIn(b"/OutputIntent", blob)
        self.assertIn(b"/GTS_PDFX", blob)
        markers = core.pdf_colour_spaces(path)
        self.assertGreaterEqual(markers["/DeviceCMYK"], 1)

    # -- reports ----------------------------------------------------------- #

    def test_gamut_report_flags_pure_green(self):
        self.run_export("--tiff=false", "--pdf=false")
        path = os.path.join(self.folder, "poster_gamut.csv")
        self.assertTrue(os.path.isfile(path))
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            rows = {row["hex"]: row for row in csv.DictReader(handle)}
        self.assertEqual(rows["#00ff00"]["status"], "OUT")
        self.assertEqual(rows["#ffffff"]["status"] if "#ffffff" in rows else "ok", "ok")
        self.assertGreater(float(rows["#00ff00"]["delta_e76"]), 20.0)

    def test_spot_table_lists_every_solid_colour(self):
        _effect, _root = self.run_export("--tiff=false", "--pdf=false")
        with open(
            os.path.join(self.folder, "poster_spots.csv"), "r", encoding="utf-8-sig", newline=""
        ) as handle:
            rows = list(csv.DictReader(handle))
        hexes = {row["hex"] for row in rows}
        self.assertIn("#e4002b", hexes)
        self.assertIn("#00ff00", hexes)
        self.assertIn("#000000", hexes)
        red = [row for row in rows if row["hex"] == "#e4002b"][0]
        self.assertEqual(red["count"], "1")
        self.assertTrue(red["cmyk"])

    def test_report_names_the_outputs(self):
        self.run_export("--tiff=true", "--pdf=false")
        with open(
            os.path.join(self.folder, "poster_cmyk.txt"), "r", encoding="utf-8"
        ) as handle:
            report = handle.read()
        self.assertIn("poster_cmyk.tif", report)
        self.assertIn("Delta E", report)
        self.assertIn("Profile:", report)

    # -- warnings layer ---------------------------------------------------- #

    def test_warnings_layer_is_opt_in(self):
        _effect, root = self.run_export("--tiff=false", "--pdf=false")
        self.assertIsNone(root.find(".//*[@id='crateink-cmyk-warnings']"))

        _effect, root = self.run_export(
            "--tiff=false", "--pdf=false", "--warnings-layer=true"
        )
        layer = root.find(".//*[@id='crateink-cmyk-warnings']")
        self.assertIsNotNone(layer)
        self.assertGreaterEqual(len(layer), 2)  # at least a green swatch + label

    # -- failing paths ----------------------------------------------------- #

    def test_reports_can_be_written_without_an_export(self):
        self.run_export("--tiff=false", "--pdf=false")
        self.assertTrue(
            os.path.isfile(os.path.join(self.folder, "poster_gamut.csv"))
        )
        self.assertFalse(
            os.path.isfile(os.path.join(self.folder, "poster_cmyk.tif"))
        )

    def test_bad_profile_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.run_export("--profile=%s" % os.path.join(self.folder, "nope.icc"))

    def test_export_reports_one_line_of_output(self):
        with mock.patch.object(cmyk_export.CmykExportExtension, "msg") as reported:
            self.run_export("--tiff=true", "--pdf=false")
        wrote = [call for call in reported.call_args_list if "Wrote" in str(call)]
        self.assertEqual(len(wrote), 1, "each run should report once, not per file")


class HelperTests(unittest.TestCase):
    def test_inkscape_executable_exists(self):
        found = cmyk_export.inkscape_executable()
        self.assertTrue(found and os.path.isfile(found), "no Inkscape CLI found")

    def test_transparency_is_flattened_onto_white(self):
        extension = cmyk_export.CmykExportExtension()
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "alpha.png")
        image = Image.new("RGBA", (4, 4), (0, 0, 0, 0))
        image.save(path)
        loaded = extension.load_page(path)
        self.assertEqual(loaded.mode, "RGB")
        self.assertEqual(loaded.getpixel((0, 0)), (255, 255, 255))


if __name__ == "__main__":
    unittest.main()

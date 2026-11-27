#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for cmyk_core.py.

Run with the interpreter Inkscape bundles:

    set PYTHONPATH=M:\\InkScape\\share\\inkscape\\extensions
    M:\\InkScape\\bin\\python.exe -m unittest discover -s . -p "test_*.py"
"""

from __future__ import annotations

import os
import tempfile
import unittest

from lxml import etree
from PIL import Image

import cmyk_core as core

SVG_NS = "http://www.w3.org/2000/svg"


def cmyk_profile():
    """First usable CMYK profile on this machine, or None."""
    profiles = core.find_cmyk_profiles(limit=1)
    return profiles[0] if profiles else None


class ColourMathTests(unittest.TestCase):
    def test_parse_hex_accepts_short_long_and_rgb(self):
        self.assertEqual(core.parse_hex("#ABC"), "#aabbcc")
        self.assertEqual(core.parse_hex("#E4002B"), "#e4002b")
        self.assertEqual(core.parse_hex("rgb(228, 0, 43)"), "#e4002b")
        self.assertEqual(core.parse_hex("  #00ff00  "), "#00ff00")

    def test_parse_hex_rejects_non_colours(self):
        for value in ("", None, "none", "currentColor", "url(#gradient)", "#12345"):
            self.assertIsNone(core.parse_hex(value), value)

    def test_rgb_to_lab_reference_values(self):
        white = core.rgb_to_lab((255, 255, 255))
        black = core.rgb_to_lab((0, 0, 0))
        red = core.rgb_to_lab((255, 0, 0))
        self.assertAlmostEqual(white[0], 100.0, places=1)
        self.assertAlmostEqual(black[0], 0.0, places=1)
        self.assertAlmostEqual(red[0], 53.24, places=1)
        self.assertAlmostEqual(red[1], 80.09, places=1)
        self.assertAlmostEqual(red[2], 67.20, places=1)

    def test_delta_e76(self):
        self.assertEqual(core.delta_e76((50, 0, 0), (50, 0, 0)), 0.0)
        self.assertAlmostEqual(core.delta_e76((0, 0, 0), (3, 4, 0)), 5.0)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.profile = cmyk_profile()
        if self.profile is None:
            self.skipTest("No CMYK ICC profile installed on this machine")

    def test_open_profile_reports_space(self):
        self.assertTrue(self.profile.is_cmyk)
        self.assertEqual(self.profile.space, "CMYK")
        self.assertTrue(self.profile.description)

    def test_rgb_profile_is_rejected_by_converter(self):
        rgb = core.find_rgb_profiles(limit=1)
        if not rgb:
            self.skipTest("No RGB profile found")
        with self.assertRaises(core.ColorToolError):
            core.Converter(rgb[0])

    def test_missing_profile_raises_readable_error(self):
        with self.assertRaises(core.ColorToolError):
            core.open_profile(os.path.join(tempfile.gettempdir(), "nope.icc"))


class ConverterTests(unittest.TestCase):
    def setUp(self):
        self.profile = cmyk_profile()
        if self.profile is None:
            self.skipTest("No CMYK ICC profile installed on this machine")
        self.converter = core.Converter(self.profile, intent="relative")

    def test_white_stays_clean(self):
        cmyk = self.converter.to_cmyk("#ffffff")
        self.assertTrue(all(0.0 <= channel <= 1.0 for channel in cmyk))
        self.assertLess(sum(cmyk), 0.05)
        self.assertLess(self.converter.delta_e("#ffffff"), 3.0)

    def test_green_is_flagged_out_of_gamut(self):
        self.assertGreater(self.converter.delta_e("#00ff00"), 20.0)

    def test_conversion_is_cached_and_stable(self):
        first = self.converter.to_cmyk("#e4002b")
        second = self.converter.to_cmyk("#E4002B")
        self.assertEqual(first, second)

    def test_round_trip_returns_rgb_triple(self):
        rgb = self.converter.round_trip_rgb("#e4002b")
        self.assertEqual(len(rgb), 3)
        self.assertTrue(all(0 <= channel <= 255 for channel in rgb))

    def test_format_and_parse_cmyk(self):
        self.assertEqual(core.format_cmyk((0.0, 0.98, 0.84, 0.0)), "0 98 84 0")
        parsed = core.parse_cmyk("0 98 84 0")
        self.assertIsNotNone(parsed)
        self.assertAlmostEqual(parsed[1], 0.98, places=2)
        self.assertAlmostEqual(core.parse_cmyk("0, 0.98, 0.84, 0")[3], 0.0)
        self.assertIsNone(core.parse_cmyk("0 98 84"))
        self.assertIsNone(core.parse_cmyk("red"))


class SpotTableTests(unittest.TestCase):
    def setUp(self):
        self.root = etree.fromstring(
            '<svg xmlns="%s" width="10mm" height="10mm"/>' % SVG_NS
        )

    def test_empty_document_has_empty_table(self):
        table = core.read_spot_table(self.root)
        self.assertEqual(len(table), 0)

    def test_write_and_read_round_trip(self):
        table = core.SpotTable()
        table.add("PANTONE 185 C", "#e4002b")
        table.add("Rich Black", "#000000", cmyk="40 30 30 100")
        core.write_spot_table(self.root, table)

        again = core.read_spot_table(self.root)
        self.assertEqual(len(again), 2)
        self.assertEqual(again.spots["spot-1"].name, "PANTONE 185 C")
        self.assertEqual(again.spots["spot-2"].cmyk, "40 30 30 100")
        self.assertIn("crateink", etree.tostring(self.root, encoding="unicode"))

    def test_table_survives_a_reparse(self):
        table = core.SpotTable()
        table.add("Über Blau", "#1b3f8b")
        core.write_spot_table(self.root, table)
        parsed = etree.fromstring(etree.tostring(self.root))
        again = core.read_spot_table(parsed)
        self.assertEqual(again.spots["spot-1"].name, "Über Blau")

    def test_namespace_is_declared_once_on_the_root(self):
        """Tagged siblings must not each carry their own xmlns declaration."""
        root = etree.fromstring(
            '<svg xmlns="%s" xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"/>'
            % SVG_NS
        )
        rects = [
            etree.SubElement(root, "{%s}rect" % SVG_NS) for _ in range(3)
        ]
        table = core.SpotTable()
        spot = table.add("PANTONE 185 C", "#e4002b")
        core.write_spot_table(root, table)
        for rect in rects:
            core.assign_object(rect, spot.id)
        core.tidy_namespaces(root)

        text = etree.tostring(root, encoding="unicode")
        self.assertEqual(text.count("xmlns:crateink"), 1)
        self.assertNotIn('<rect xmlns:crateink', text)
        self.assertIn("xmlns:crateink", text.split(">", 1)[0])
        self.assertIn("xmlns:sodipodi", text)

    def test_ensure_for_hex_is_idempotent(self):
        table = core.SpotTable()
        first = table.ensure_for_hex("#e4002b")
        second = table.ensure_for_hex("#E4002B", name="PANTONE 185 C")
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(table), 1)

    def test_remove_clears_references(self):
        table = core.SpotTable()
        spot = table.add("Brand Red", "#e4002b")
        core.write_spot_table(self.root, table)
        rect = etree.SubElement(self.root, "{%s}rect" % SVG_NS)
        core.assign_object(rect, spot.id)
        self.assertEqual(len(core.objects_for_spot(self.root, spot.id)), 1)

        core.remove_spot_table(self.root)
        self.assertEqual(len(core.read_spot_table(self.root)), 0)
        self.assertNotIn(core.ATTR_SPOT, rect.attrib)

    def test_by_hex_and_by_name(self):
        table = core.SpotTable()
        spot = table.add("PANTONE 185 C", "#e4002b")
        self.assertEqual(table.by_hex("#E4002B")[0].id, spot.id)
        self.assertEqual(table.by_name("pantone 185 c").id, spot.id)
        self.assertIsNone(table.by_name("nothing"))


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.table = core.SpotTable()
        self.red = self.table.add("PANTONE 185 C", "#e4002b")
        self.black = self.table.add("Rich Black", "#000000")
        self.uses = [
            core.ColorUse("#e4002b", ["a", "b"], ["c"]),
            core.ColorUse("#000000", ["d"]),
        ]

    def test_spot_rows_carry_counts_and_cmyk(self):
        converter = None
        profile = cmyk_profile()
        if profile:
            converter = core.Converter(profile)
        rows = core.build_spot_rows(self.table, self.uses, converter)
        self.assertEqual(len(rows), 2)
        red_row = [row for row in rows if row["hex"] == "#e4002b"][0]
        self.assertEqual(red_row["count"], "3")
        self.assertEqual(red_row["fill_count"], "2")
        self.assertEqual(red_row["stroke_count"], "1")
        self.assertEqual(red_row["rgb"], "228, 0, 43")
        if converter:
            self.assertTrue(red_row["cmyk"])
            self.assertTrue(red_row["delta_e76"])

    def test_gamut_rows_sort_worst_first_and_flag(self):
        profile = cmyk_profile()
        if profile is None:
            self.skipTest("No CMYK ICC profile installed on this machine")
        converter = core.Converter(profile)
        uses = [core.ColorUse("#00ff00", ["a"]), core.ColorUse("#ffffff", ["b"])]
        rows = core.build_gamut_rows(uses, converter, threshold=6.0)
        self.assertEqual(rows[0]["hex"], "#00ff00")
        self.assertEqual(rows[0]["status"], "OUT")
        self.assertEqual(rows[-1]["status"], "ok")

    def test_csv_round_trip_with_accents(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "spots.csv")
            rows = core.build_spot_rows(self.table, self.uses)
            core.write_csv(path, core.SPOT_COLUMNS, rows)
            back = core.read_csv(path)
            self.assertEqual(len(back), 2)
            names = {row["name"] for row in back}
            self.assertIn("PANTONE 185 C", names)
            self.assertIn("spot_id", back[0])

    def test_parse_name_overrides(self):
        text = """
        #e4002b = PANTONE 185 C
        ; not a comment style we support, ignored
        #000000=Rich Black
        nonsense line
        #ffffff =
        """
        mapping = core.parse_name_overrides(text)
        self.assertEqual(mapping["#e4002b"], "PANTONE 185 C")
        self.assertEqual(mapping["#000000"], "Rich Black")
        self.assertNotIn("#ffffff", mapping)

    def test_format_report_mentions_names(self):
        report = core.format_report(self.table, self.uses)
        self.assertIn("PANTONE 185 C", report)
        self.assertIn("Distinct solid colours: 2", report)


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.profile = cmyk_profile()
        self.folder = tempfile.mkdtemp()

    def test_cmyk_tiff_keeps_mode_profile_and_dpi(self):
        image = Image.new("CMYK", (16, 16), (0, 255, 255, 0))
        path = os.path.join(self.folder, "plate.tif")
        icc = self.profile.icc_bytes if self.profile else None
        core.save_cmyk_tiff(image, path, dpi=300, icc_bytes=icc)

        with Image.open(path) as opened:
            self.assertEqual(opened.mode, "CMYK")
            self.assertEqual(opened.info.get("dpi"), (300.0, 300.0))
            if icc:
                self.assertTrue(opened.info.get("icc_profile"))

    def test_cmyk_tiff_rejects_rgb(self):
        with self.assertRaises(core.ColorToolError):
            core.save_cmyk_tiff(
                Image.new("RGB", (4, 4)), os.path.join(self.folder, "x.tif")
            )

    def test_flattened_pdf_is_devicacmyk(self):
        image = Image.new("CMYK", (8, 8), (0, 255, 255, 0))
        path = os.path.join(self.folder, "flat.pdf")
        core.save_cmyk_pdf(image, path, dpi=150)
        spaces = core.pdf_colour_spaces(path)
        self.assertGreaterEqual(spaces["/DeviceCMYK"], 1)
        self.assertEqual(spaces["/DeviceRGB"], 0)

    def test_strip_double_ext(self):
        self.assertEqual(core.strip_double_ext("poster.svg", ".tif"), "poster.tif")
        self.assertEqual(core.strip_double_ext("a.b.svg", "pdf"), "a.b.pdf")


if __name__ == "__main__":
    unittest.main()

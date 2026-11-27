#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for spot_color.py -- scan, naming and round-trip survival.

Run with:

    set PYTHONPATH=M:\\InkScape\\share\\inkscape\\extensions
    M:\\InkScape\\bin\\python.exe -m unittest discover -s . -p "test_*.py"
"""

from __future__ import annotations

import csv
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from lxml import etree

import inkex
from inkex.tester import TestCase
from inkex.tester.inx import InxMixin

import cmyk_core as core
import cmyk_svg as svg_tools
import spot_color

SVG_HEAD = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:xlink="http://www.w3.org/1999/xlink"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="100mm" height="100mm" viewBox="0 0 100 100" version="1.1">
  <defs>
    <linearGradient id="grad">
      <stop offset="0" stop-color="#ffffff"/>
      <stop offset="1" stop-color="#000000"/>
    </linearGradient>
  </defs>
  <g inkscape:groupmode="layer" inkscape:label="Artwork" id="layer1">
%s
  </g>
</svg>
"""

BODY = """    <rect id="r1" x="0" y="0" width="10" height="10" style="fill:#e4002b"/>
    <rect id="r2" x="10" y="0" width="10" height="10" style="fill:#e4002b"/>
    <rect id="r3" x="20" y="0" width="10" height="10"
          style="fill:none;stroke:#1b3f8b;stroke-width:2"/>
    <rect id="g1" x="30" y="0" width="10" height="10" style="fill:url(#grad)"/>
    <text id="t1" x="0" y="50" style="fill:#000000">Hello</text>"""


def inkscape_cli() -> str:
    """Path to the Inkscape CLI next to the interpreter running the tests."""
    name = "inkscape.com" if os.name == "nt" else "inkscape"
    candidate = os.path.join(os.path.dirname(sys.executable), name)
    return candidate if os.path.isfile(candidate) else ""


class SpotColourTests(InxMixin, TestCase):
    effect_class = spot_color.SpotColourExtension
    stderr_protect = False  # the extension reports through stderr on purpose

    def setUp(self):
        super().setUp()
        self.folder = tempfile.mkdtemp(prefix="crateink-test-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.infile = os.path.join(self.folder, "artwork.svg")
        with open(self.infile, "w", encoding="utf-8") as handle:
            handle.write(SVG_HEAD % BODY)
        self.csv_path = os.path.join(self.folder, "artwork_spots.csv")

    # -- helpers ----------------------------------------------------------- #

    def run_extension(self, action: str, *extra):
        args = [
            "--action=%s" % action,
            "--folder=%s" % self.folder,
            "--csv-file=%s" % self.csv_path,
            "--open-folder=false",
        ]
        args.extend(extra)
        effect = self.assertEffect(self.infile, args=args)
        return effect, etree.fromstring(effect.test_output.getvalue())

    def read_csv(self):
        with open(self.csv_path, "r", encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))

    def write_csv(self, rows):
        with open(self.csv_path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=core.SPOT_COLUMNS)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)

    # -- inx --------------------------------------------------------------- #

    def test_inx_files_are_schema_valid(self):
        for name in ("spot_color.inx", "cmyk_export.inx"):
            path = os.path.join(os.path.dirname(__file__), name)
            if not os.path.isfile(path):
                continue
            with self.subTest(inx=name):
                self.assertInxSchemaValid(path)

    # -- scan -------------------------------------------------------------- #

    def test_scan_finds_solid_colours_and_skips_gradients(self):
        _effect, root = self.run_extension("scan")
        table = core.read_spot_table(root)
        hexes = sorted(spot.hex for spot in table)
        self.assertEqual(hexes, ["#000000", "#1b3f8b", "#e4002b"])

        rows = self.read_csv()
        by_hex = {row["hex"]: row for row in rows}
        self.assertEqual(by_hex["#e4002b"]["fill_count"], "2")
        self.assertEqual(by_hex["#e4002b"]["count"], "2")
        self.assertEqual(by_hex["#1b3f8b"]["stroke_count"], "1")
        self.assertEqual(by_hex["#000000"]["count"], "1")

    def test_scan_tags_the_objects(self):
        _effect, root = self.run_extension("scan")
        tagged = [
            node.get("id") for node in root.iter() if core.ATTR_SPOT in node.attrib
        ]
        self.assertIn("r1", tagged)
        self.assertIn("r2", tagged)
        self.assertIn("r3", tagged)
        self.assertNotIn("g1", tagged)

    def test_scan_records_gradients_in_the_report(self):
        self.run_extension("scan")
        with open(
            os.path.join(self.folder, "artwork_spots.txt"), "r", encoding="utf-8"
        ) as handle:
            report = handle.read()
        self.assertIn("gradient or pattern", report)
        self.assertIn("g1", report)

    def test_scan_is_idempotent(self):
        self.run_extension("scan")
        first = self.read_csv()
        self.run_extension("scan")
        second = self.read_csv()
        self.assertEqual(len(first), len(second))
        self.assertEqual(sorted(r["spot_id"] for r in first), sorted(r["spot_id"] for r in second))

    def test_scan_keeps_existing_names(self):
        self.run_extension("scan")
        rows = self.read_csv()
        for row in rows:
            if row["hex"] == "#e4002b":
                row["name"] = "PANTONE 185 C"
        self.write_csv(rows)

        _effect, root = self.run_extension("scan")
        table = core.read_spot_table(root)
        names = {spot.name for spot in table}
        self.assertIn("PANTONE 185 C", names)

    def test_overrides_field_renames_without_csv_editing(self):
        _effect, root = self.run_extension(
            "scan", "--overrides=#e4002b = PANTONE 185 C; #1b3f8b = Deep Blue"
        )
        table = core.read_spot_table(root)
        names = {spot.hex: spot.name for spot in table}
        self.assertEqual(names["#e4002b"], "PANTONE 185 C")
        self.assertEqual(names["#1b3f8b"], "Deep Blue")

        rows = {row["hex"]: row for row in self.read_csv()}
        self.assertEqual(rows["#e4002b"]["name"], "PANTONE 185 C")

    def test_apply_reads_names_from_csv(self):
        self.run_extension("scan")
        rows = self.read_csv()
        for row in rows:
            row["name"] = {"#e4002b": "PANTONE 185 C", "#1b3f8b": "Pantone 289 C"}.get(
                row["hex"], row["name"]
            )
        self.write_csv(rows)

        _effect, root = self.run_extension("apply")
        table = core.read_spot_table(root)
        names = {spot.hex: spot.name for spot in table}
        self.assertEqual(names["#e4002b"], "PANTONE 185 C")
        self.assertEqual(names["#1b3f8b"], "Pantone 289 C")

        # Two spot names survive a save/reload cycle: the XML is the source of
        # truth, so re-parsing must yield the same associations.
        again = core.read_spot_table(etree.fromstring(etree.tostring(root)))
        self.assertEqual({spot.hex: spot.name for spot in again}, names)

    def test_apply_picks_up_a_new_row_for_a_new_colour(self):
        self.run_extension("scan")
        rows = self.read_csv()
        rows.append(
            {
                "spot_id": "spot-99",
                "name": "Extra Green",
                "hex": "#00ff00",
                "rgb": "0, 255, 0",
                "count": "0",
                "fill_count": "0",
                "stroke_count": "0",
                "cmyk": "",
                "delta_e76": "",
                "intent": "relative",
                "note": "",
            }
        )
        self.write_csv(rows)

        _effect, root = self.run_extension("apply")
        table = core.read_spot_table(root)
        names = {spot.hex: spot.name for spot in table}
        self.assertEqual(names["#00ff00"], "Extra Green")

    def test_clear_removes_table_and_references(self):
        effect, _root = self.run_extension("scan")
        scanned = os.path.join(self.folder, "scanned.svg")
        with open(scanned, "wb") as handle:
            handle.write(effect.test_output.getvalue())

        with open(scanned, "rb") as handle:
            self.infile = scanned
        _effect, root = self.run_extension("clear")
        self.assertEqual(len(core.read_spot_table(root)), 0)
        self.assertFalse(
            [node for node in root.iter() if core.ATTR_SPOT in node.attrib]
        )

    # -- the most important test ------------------------------------------ #

    def test_round_trip_through_stock_inkscape(self):
        """A stock Inkscape save must keep the names; no extension required."""
        exe = inkscape_cli()
        if not exe:
            self.skipTest("Inkscape CLI not found next to the interpreter")

        effect, root = self.run_extension(
            "scan", "--overrides=#e4002b = PANTONE 185 C; #1b3f8b = Deep Blue"
        )
        authored = os.path.join(self.folder, "authored.svg")
        with open(authored, "wb") as handle:
            handle.write(effect.test_output.getvalue())

        plain = os.path.join(self.folder, "stock-plain.svg")
        result = subprocess.run(
            [exe, authored, "--export-filename=%s" % plain, "--export-plain-svg"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=180,
        )
        self.assertTrue(
            os.path.isfile(plain),
            "Inkscape did not write a plain SVG:\n%s"
            % (result.stdout or b"").decode("utf-8", "replace")[-1000:],
        )

        with open(plain, "rb") as handle:
            reloaded = etree.fromstring(handle.read())
        table = core.read_spot_table(reloaded)
        names = {spot.hex: spot.name for spot in table}
        self.assertEqual(names["#e4002b"], "PANTONE 185 C")
        self.assertEqual(names["#1b3f8b"], "Deep Blue")
        tagged = [node for node in reloaded.iter() if core.ATTR_SPOT in node.attrib]
        self.assertGreaterEqual(len(tagged), 3)

    # -- failing paths ----------------------------------------------------- #

    def test_apply_without_csv_aborts_with_a_message(self):
        with self.assertRaises(SystemExit):
            self.run_extension("apply")

    def test_explicit_bad_profile_aborts(self):
        with self.assertRaises(SystemExit):
            self.run_extension("scan", "--profile=%s" % os.path.join(self.folder, "x.icc"))

    def test_unknown_action_is_rejected(self):
        with self.assertRaises((inkex.AbortExtension, SystemExit)):
            self.run_extension("nonsense")

    def test_scan_prints_one_line_of_output(self):
        with mock.patch.object(spot_color.SpotColourExtension, "msg") as reported:
            self.run_extension("scan")
        wrote = [call for call in reported.call_args_list if "Wrote" in str(call)]
        self.assertEqual(len(wrote), 1, "each run should report once, not per file")


class RevealTests(unittest.TestCase):
    """Opening the file manager must not leave a child process behind."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="crateink-reveal-")
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_file_is_revealed_by_a_finished_subprocess(self):
        path = os.path.join(self.folder, "spots.csv")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("a,b\n")
        with mock.patch.object(svg_tools.subprocess, "run") as run:
            with mock.patch.object(svg_tools.os, "startfile", create=True) as startfile:
                svg_tools.reveal(path)
        run.assert_called_once()
        self.assertEqual(run.call_args[0][0][0], "explorer")
        self.assertIn("/select,", run.call_args[0][0][1])
        startfile.assert_not_called()

    def test_folder_opens_without_a_subprocess(self):
        with mock.patch.object(svg_tools.subprocess, "run") as run:
            with mock.patch.object(svg_tools.os, "startfile", create=True) as startfile:
                svg_tools.reveal(self.folder)
        startfile.assert_called_once_with(self.folder)
        run.assert_not_called()

    def test_bad_path_never_raises(self):
        with mock.patch.object(svg_tools.subprocess, "run", side_effect=OSError("no shell")):
            with mock.patch.object(svg_tools.os, "startfile", create=True, side_effect=OSError):
                svg_tools.reveal(os.path.join(self.folder, "missing.csv"))
        svg_tools.reveal("")


class ColourOfTests(unittest.TestCase):
    """The paint resolution rules, without running a whole extension."""

    def load(self, body):
        svg = inkex.load_svg(
            "<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'>%s</svg>"
            % body
        ).getroot()
        return svg

    def test_inherited_fill_is_resolved(self):
        svg = self.load("<g fill='#e4002b'><rect id='r' width='5' height='5'/></g>")
        rect = svg.getElementById("r")
        self.assertEqual(svg_tools.colour_of(rect, "fill")[0], "#e4002b")

    def test_named_colour_is_resolved(self):
        svg = self.load("<rect id='r' width='5' height='5' fill='red'/>")
        self.assertEqual(svg_tools.colour_of(svg.getElementById("r"))[0], "#ff0000")

    def test_gradient_is_reported_not_silently_skipped(self):
        svg = self.load(
            "<defs><linearGradient id='g'><stop offset='0' stop-color='#fff'/>"
            "<stop offset='1' stop-color='#000'/></linearGradient></defs>"
            "<rect id='r' width='5' height='5' fill='url(#g)'/>"
        )
        hex_value, problem = svg_tools.colour_of(svg.getElementById("r"))
        self.assertIsNone(hex_value)
        self.assertEqual(problem, "gradient")

    def test_none_and_transparent_are_ignored(self):
        svg = self.load(
            "<rect id='a' width='5' height='5' fill='none'/>"
            "<rect id='b' width='5' height='5' fill='rgba(1,2,3,0)'/>"
        )
        self.assertEqual(svg_tools.colour_of(svg.getElementById("a"))[1], "none")
        self.assertIsNone(svg_tools.colour_of(svg.getElementById("b"))[0])

    def test_current_color_is_resolved(self):
        svg = self.load(
            "<rect id='r' width='5' height='5' color='#123456' fill='currentColor'/>"
        )
        self.assertEqual(svg_tools.colour_of(svg.getElementById("r"))[0], "#123456")


if __name__ == "__main__":
    unittest.main()


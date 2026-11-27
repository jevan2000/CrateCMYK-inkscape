#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Guards the contract between the .inx dialogs and the Python argument parsers.

Inkscape passes every widget as ``--<param name>=<value>``, verbatim, and also
passes ``--tab=<selected page>`` for any notebook. A mismatch is invisible to
tests that call the extension directly, and the extension simply refuses to run
from the GUI. That is exactly what happened once; these tests keep it fixed.
"""

from __future__ import annotations

import os
import unittest

from inkex.inx import InxFile
from inkex.tester.inx import InxMixin

import cmyk_export
import spot_color

HERE = os.path.dirname(os.path.abspath(__file__))


class InxParityTests(InxMixin, unittest.TestCase):
    """Each .inx must describe exactly the arguments its script accepts."""

    extensions = (
        ("spot_color.inx", spot_color.SpotColourExtension),
        ("cmyk_export.inx", cmyk_export.CmykExportExtension),
    )

    def test_params_match_argparse(self):
        for filename, cls in self.extensions:
            with self.subTest(inx=filename):
                inx = InxFile(os.path.join(HERE, filename))
                # Checks names, types, defaults and option choices.
                self.assertParams(inx, cls)

    def test_schema_is_valid(self):
        for filename, _cls in self.extensions:
            with self.subTest(inx=filename):
                self.assertInxSchemaValid(os.path.join(HERE, filename))

    def test_inkscape_argument_shape_is_accepted(self):
        """Parse the exact command line Inkscape builds for each dialog."""
        import shutil
        import tempfile

        folder = tempfile.mkdtemp(prefix="crateink-args-")
        self.addCleanup(shutil.rmtree, folder, True)
        infile = os.path.join(folder, "input.svg")
        with open(infile, "w", encoding="utf-8") as handle:
            handle.write('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')

        cases = {
            "spot_color.inx": (
                spot_color.SpotColourExtension,
                [
                    infile,
                    "--tab=spot_page",
                    "--action=scan",
                    "--folder=" + folder,
                    "--csv-file=" + os.path.join(folder, "art_spots.csv"),
                    "--overrides=",
                    "--profile=",
                    "--intent=relative",
                    "--threshold=6.0",
                    "--open-folder=true",
                    "--id=rect1",
                    "--selected-nodes=rect1",
                ],
            ),
            "cmyk_export.inx": (
                cmyk_export.CmykExportExtension,
                [
                    infile,
                    "--tab=output_page",
                    "--folder=" + folder,
                    "--basename=art",
                    "--tiff=true",
                    "--pdf=true",
                    "--pdf-mode=auto",
                    "--dpi=300",
                    "--pdf-x=false",
                    "--open-folder=true",
                    "--profile=",
                    "--intent=relative",
                    "--bpc=true",
                    "--engine=",
                    "--install-engine=true",
                    "--threshold=6",
                    "--warnings-layer=false",
                    "--id=rect1",
                    "--selected-nodes=rect1",
                ],
            ),
        }
        for filename, (cls, args) in cases.items():
            with self.subTest(inx=filename):
                effect = cls()
                effect.parse_arguments(args)
                self.assertTrue(effect.options.tab, "the notebook page was not read")
                self.assertEqual(effect.options.folder, folder)

    def test_every_inx_param_has_an_argument(self):
        """A param Inkscape sends but Python ignores breaks the whole dialog."""
        for filename, cls in self.extensions:
            inx = InxFile(os.path.join(HERE, filename))
            parser = cls().arg_parser
            known = {
                action.option_strings[0].lstrip("-")
                for action in parser._optionals._actions
                if action.option_strings
            }
            for param in inx.params:
                with self.subTest(inx=filename, param=param.name):
                    self.assertIn(param.name, known)

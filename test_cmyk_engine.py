#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for cmyk_engine.py -- discovery and the Ghostscript command line."""

from __future__ import annotations

import os
import tempfile
import unittest

import cmyk_engine as engine


class PlatformTests(unittest.TestCase):
    def test_platform_key_has_a_dash(self):
        key = engine.platform_key()
        self.assertIn("-", key)
        self.assertTrue(key.split("-")[0] in ("windows", "macos", "linux"))

    def test_user_engine_dir_is_under_a_user_location(self):
        path = engine.user_engine_dir()
        self.assertTrue(os.path.isabs(path))
        self.assertIn("crateink-cmyk", path)

    def test_manifest_parses(self):
        manifest = engine.load_manifest()
        self.assertIn("engines", manifest)

    def test_missing_explicit_path_falls_back_to_discovery(self):
        missing = os.path.join(tempfile.gettempdir(), "definitely-not-gs.exe")
        found = engine.find_ghostscript(missing)
        # Whatever is found must not be the path we were given.
        self.assertTrue(found is None or found.source != "manual")


class ArgumentTests(unittest.TestCase):
    def test_cmyk_flags_are_present(self):
        args = engine.build_gs_args("in.pdf", "out.pdf", "press.icc")
        for required in (
            "-sColorConversionStrategy=CMYK",
            "-dProcessColorModel=/DeviceCMYK",
            "-sOutputICCProfile=press.icc",
            "-dRenderIntent=1",
            "-dBlackPtComp=1",
        ):
            self.assertIn(required, args)
        self.assertEqual(args[-1], "in.pdf")
        self.assertIn("-sOutputFile=out.pdf", args)

    def test_intent_and_bpc_are_mapped(self):
        args = engine.build_gs_args(
            "in.pdf", "out.pdf", "p.icc", intent="absolute", black_point_compensation=False
        )
        self.assertIn("-dRenderIntent=3", args)
        self.assertIn("-dBlackPtComp=0", args)

    def test_pdfx_adds_flag_and_reads_def_before_input(self):
        args = engine.build_gs_args(
            "in.pdf", "out.pdf", "p.icc", pdf_x=True, extra_inputs=["def.ps"]
        )
        self.assertIn("-dPDFX", args)
        self.assertLess(args.index("def.ps"), args.index("in.pdf"))
        self.assertLess(args.index("-sOutputFile=out.pdf"), args.index("def.ps"))

    def test_describe_without_engine_is_honest(self):
        text = engine.describe_engine(None)
        self.assertIn("flattened", text)


class InstallTests(unittest.TestCase):
    def test_manifest_entry_has_url_and_checksum(self):
        entry = engine.manifest_entry("windows-x64")
        if entry is None:
            self.skipTest("No Windows entry pinned")
        self.assertTrue(entry["url"].startswith("https://"))
        self.assertEqual(len(entry["sha256"]), 64)
        self.assertEqual(entry["kind"], "nsis")

    def test_unknown_platform_reports_clearly(self):
        with self.assertRaises(Exception) as caught:
            engine.install_ghostscript(entry={"url": "", "sha256": ""})
        self.assertIn("incomplete", str(caught.exception).lower())


if __name__ == "__main__":
    unittest.main()

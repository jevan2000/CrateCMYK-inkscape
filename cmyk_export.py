#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cmyk_export.py -- colour-managed CMYK output for Inkscape.

Inkscape's PDF export is RGB only, so this extension renders the page with
Inkscape and then converts through a real ICC profile:

* **CMYK TIFF** -- always available, lcms2 via Pillow, profile embedded.
* **CMYK PDF** -- vector, via Ghostscript, when an engine can be found or
  installed; otherwise a clearly labelled flattened fallback.
* **Spot table + gamut report** -- CSV next to the export, every colour with
  its object count and the Delta E it will shift by on press.

It never edits the artwork's colours.  Getting a CMYK document mode into
Inkscape is not possible; pretending otherwise would be worse than the gap.

This program is free software; you can redistribute it and/or modify it under
the terms of the GNU General Public License version 3, or (at your option) any
later version.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from typing import Dict, List, Optional, Tuple

import inkex
from PIL import Image

import cmyk_core as core
import cmyk_engine as engine
import cmyk_svg as svg_tools

PDF_MODES = ("auto", "vector", "flattened")


def inkscape_executable() -> Optional[str]:
    """The Inkscape CLI that belongs to this installation."""
    configured = os.environ.get("INKSCAPE_COMMAND")
    if configured and os.path.isfile(configured):
        return configured
    names = ("inkscape.com", "inkscape.exe") if os.name == "nt" else ("inkscape",)
    for name in names:
        candidate = os.path.join(os.path.dirname(sys.executable), name)
        if os.path.isfile(candidate):
            return candidate
    return shutil.which("inkscape")


class CmykExportExtension(inkex.EffectExtension):
    """Convert the page to CMYK TIFF and/or PDF through an ICC profile."""

    def add_arguments(self, parser):
        # Inkscape passes the selected notebook page as --tab=<page>.
        parser.add_argument("--tab", default="", help="Selected notebook page (ignored)")
        parser.add_argument("--folder", type=str, default="")
        parser.add_argument("--basename", type=str, default="")
        parser.add_argument("--dpi", type=float, default=300.0)
        parser.add_argument("--tiff", type=inkex.Boolean, default=True)
        parser.add_argument("--pdf", type=inkex.Boolean, default=True)
        parser.add_argument("--pdf-mode", type=str, default="auto", choices=PDF_MODES)
        parser.add_argument("--pdf-x", type=inkex.Boolean, dest="pdf_x", default=False)
        parser.add_argument("--profile", type=str, default="")
        parser.add_argument("--intent", type=str, default="relative", choices=core.INTENTS)
        parser.add_argument("--bpc", type=inkex.Boolean, default=True)
        parser.add_argument("--engine", type=str, default="")
        parser.add_argument(
            "--install-engine", type=inkex.Boolean, dest="install_engine", default=True
        )
        parser.add_argument("--threshold", type=float, default=6.0)
        parser.add_argument(
            "--warnings-layer", type=inkex.Boolean, dest="warnings_layer", default=False
        )
        parser.add_argument("--open-folder", type=inkex.Boolean, dest="open_folder", default=True)

    # -- setup ------------------------------------------------------------- #

    def profile(self) -> core.ProfileInfo:
        if self.options.profile:
            return core.open_profile(self.options.profile)
        found = core.find_cmyk_profiles(limit=1)
        if found:
            return found[0]

        # Nothing on the system: a managed engine ships a usable CMYK profile.
        known = engine.find_ghostscript(self.options.engine)
        if known:
            bundled = engine.bundled_cmyk_profile(known.path)
            if bundled:
                self.msg("Using the CMYK profile that ships with Ghostscript: %s" % bundled)
                return core.open_profile(bundled)
        if self.options.install_engine:
            try:
                installed = engine.install_ghostscript(progress=self.msg)
                bundled = engine.bundled_cmyk_profile(installed.path)
                if bundled:
                    return core.open_profile(bundled)
            except core.ColorToolError:
                pass

        raise core.ColorToolError(
            "No CMYK ICC profile found on this machine.\n\n"
            "Pick your printer's profile in the Colour tab, or install one into "
            "the Windows colour directory, then run again."
        )

    def converter(self) -> core.Converter:
        profile = self.profile()
        source = None
        source_path = svg_tools.document_source_profile(self.svg)
        if source_path:
            try:
                info = core.open_profile(source_path)
                if info.space == "RGB":
                    from PIL import ImageCms

                    source = ImageCms.getOpenProfile(info.path)
            except core.ColorToolError:
                source = None
        return core.Converter(
            profile,
            source_profile=source,
            intent=self.options.intent,
            black_point_compensation=bool(self.options.bpc),
        )

    def names(self, folder: str) -> Tuple[str, str]:
        stem = (self.options.basename or "").strip() or svg_tools.document_stem(self)
        stem = "".join(ch for ch in stem if ch not in '<>:"/\\|?*').strip() or "document"
        return folder, stem

    # -- rendering --------------------------------------------------------- #

    def stage_document(self) -> str:
        """Write the current document to a temp SVG next to the original.

        Staying in the document's own folder matters: linked images use
        relative paths, and a temp directory elsewhere would break them.  If
        that folder is not writable, fall back to a temp dir rather than fail.
        """
        from lxml import etree

        payload = etree.tostring(
            self.svg, xml_declaration=True, encoding="utf-8", pretty_print=False
        )
        stem = svg_tools.document_stem(self)
        for folder in (self.document_folder_for_render(), None):
            try:
                if folder is None:
                    folder = tempfile.mkdtemp(prefix="crateink-stage-")
                path = os.path.join(
                    folder, ".crateink-%s-%s.svg" % (stem, uuid.uuid4().hex[:8])
                )
                with open(path, "wb") as handle:
                    handle.write(payload)
                return path
            except OSError:
                continue
        raise core.ColorToolError(
            "Could not write a temporary copy of the document to render it."
        )

    def document_folder_for_render(self) -> str:
        path = self.document_path() or ""
        if path and os.path.isdir(os.path.dirname(path)):
            return os.path.dirname(path)
        return tempfile.gettempdir()

    def render(self, svg_path: str, target: str, dpi: Optional[float] = None) -> str:
        """Render the page with Inkscape's own exporter."""
        exe = inkscape_executable()
        if not exe:
            raise core.ColorToolError(
                "Could not find Inkscape's command line tool next to the Python "
                "interpreter (%s).\n\nExport from the GUI instead, or set the "
                "INKSCAPE_COMMAND environment variable." % sys.executable
            )
        kind = os.path.splitext(target)[1].lstrip(".").lower()
        command = [exe, svg_path, "--export-area-page", "--export-filename=%s" % target]
        if kind == "png":
            command.extend(
                ["--export-type=png", "--export-dpi=%s" % (dpi or 300)]
            )
        elif kind == "pdf":
            command.extend(["--export-type=pdf"])
        else:
            raise core.ColorToolError("Unsupported render target: %s" % kind)

        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=1800,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        output = (result.stdout or b"").decode("utf-8", "replace")
        if result.returncode != 0 or not os.path.isfile(target):
            raise core.ColorToolError(
                "Inkscape could not render the page (exit code %s).\n\n%s"
                % (result.returncode, output[-1500:] or "(no output)")
            )
        return target

    def load_page(self, png_path: str) -> Image.Image:
        """Open the render and flatten transparency onto white paper."""
        with Image.open(png_path) as image:
            image.load()
            if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                rgba = image.convert("RGBA")
                paper = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                return Image.alpha_composite(paper, rgba).convert("RGB")
            return image.convert("RGB")

    # -- engine ------------------------------------------------------------ #

    def resolve_engine(self) -> Optional[engine.EngineInfo]:
        found = engine.find_ghostscript(self.options.engine, progress=self.msg)
        if found:
            return found
        if not self.options.install_engine:
            return None
        try:
            return engine.install_ghostscript(progress=self.msg)
        except core.ColorToolError as error:
            self.msg(str(error))
            return None

    # -- main -------------------------------------------------------------- #

    def effect(self):
        try:
            converter = self.converter()
        except core.ColorToolError as error:
            raise inkex.AbortExtension(str(error))

        folder = svg_tools.resolve_folder(self, self.options.folder)
        folder, stem = self.names(folder)
        dpi = max(72.0, float(self.options.dpi or 300.0))

        scan = svg_tools.scan_colours(self.svg)
        table = core.read_spot_table(self.svg)
        for use in scan.uses:
            if not table.by_hex(use.hex):
                # Unnamed colours still belong in the export table.
                table.add(use.hex, use.hex)

        pdf_mode = (self.options.pdf_mode or "auto").lower()
        use_engine = False
        engine_info: Optional[engine.EngineInfo] = None
        if self.options.pdf and pdf_mode != "flattened":
            engine_info = self.resolve_engine()
            use_engine = engine_info is not None
            if pdf_mode == "vector" and use_engine is False:
                raise inkex.AbortExtension(
                    "A vector CMYK PDF needs Ghostscript, and none could be found "
                    "or installed.\n\nInstall Ghostscript from ghostscript.com and "
                    "enter the path in the Colour engine field, or switch the PDF "
                    "mode to 'flattened'."
                )

        report: List[str] = ["CMYK export", "-----------"]
        written: List[str] = []
        stage = None
        workdir = tempfile.mkdtemp(prefix="crateink-cmyk-out-")
        try:
            stage = self.stage_document()
            png_path = None
            cmyk_image = None

            need_raster = bool(self.options.tiff) or (
                bool(self.options.pdf) and not use_engine
            )
            if need_raster:
                png_path = os.path.join(workdir, "page.png")
                self.render(stage, png_path, dpi=dpi)
                cmyk_image = converter.to_cmyk_image(self.load_page(png_path))

            if self.options.tiff and cmyk_image is not None:
                tiff_path = os.path.join(folder, stem + "_cmyk.tif")
                core.save_cmyk_tiff(
                    cmyk_image, tiff_path, dpi=dpi, icc_bytes=converter.cmyk_profile.icc_bytes
                )
                written.append(tiff_path)
                report.append(
                    "TIFF: %s  (CMYK, %d dpi, profile embedded, LZW)"
                    % (tiff_path, int(dpi))
                )

            if self.options.pdf:
                rgb_pdf = os.path.join(workdir, "page.pdf")
                self.render(stage, rgb_pdf)
                if use_engine and engine_info is not None:
                    pdf_path = os.path.join(folder, stem + "_cmyk.pdf")
                    engine.convert_pdf_to_cmyk(
                        rgb_pdf,
                        pdf_path,
                        converter.cmyk_profile.path,
                        engine_info,
                        intent=converter.intent,
                        black_point_compensation=bool(self.options.bpc),
                        pdf_x=bool(self.options.pdf_x),
                        condition=converter.cmyk_profile.description,
                        title=stem,
                    )
                    written.append(pdf_path)
                    markers = core.pdf_colour_spaces(pdf_path)
                    report.append(
                        "PDF: %s  (vector, Ghostscript %s, %s)"
                        % (
                            pdf_path,
                            engine_info.version,
                            "PDF/X-1a output intent"
                            if self.options.pdf_x
                            else "DeviceCMYK, no output intent",
                        )
                    )
                    report.append(
                        "  colour space markers: %s"
                        % ", ".join(
                            "%s=%d" % (key, value)
                            for key, value in markers.items()
                            if key.startswith("/")
                        )
                    )
                else:
                    pdf_path = os.path.join(folder, stem + "_cmyk-flattened.pdf")
                    core.save_cmyk_pdf(cmyk_image, pdf_path, dpi=dpi)
                    written.append(pdf_path)
                    report.append(
                        "PDF: %s  (FLATTENED at %d dpi - text is no longer vector; "
                        "no CMYK vector converter available)"
                        % (pdf_path, int(dpi))
                    )

            report.append("")
            report.append("Document: %s" % (self.document_path() or "(never saved)"))
            report.append(
                "Profile: %s (%s%s)"
                % (
                    converter.cmyk_profile.description
                    or os.path.basename(converter.cmyk_profile.path),
                    converter.intent,
                    ", black point compensation" if self.options.bpc else "",
                )
            )
            report.append(
                "Engine: %s"
                % engine.describe_engine(engine_info if use_engine else None)
            )
            report.append("Resolution: %d dpi" % int(dpi))

            gamut_rows = core.build_gamut_rows(
                scan.uses, converter, threshold=self.options.threshold
            )
            flagged = [row for row in gamut_rows if row["status"] == "OUT"]
            report.append(
                "Colours shifting by Delta E >= %g: %d of %d"
                % (self.options.threshold, len(flagged), len(gamut_rows))
            )
            for row in flagged[:15]:
                report.append(
                    "  %s  dE %s  ->  CMYK %s  (%s objects)"
                    % (row["hex"], row["delta_e76"], row["cmyk"], row["count"])
                )
            if len(flagged) > 15:
                report.append("  ... %d more in the gamut report" % (len(flagged) - 15))
            if scan.gradients:
                report.append(
                    "Not checked (gradient or pattern): %s"
                    % ", ".join(scan.gradients[:10])
                )

            spots_csv = os.path.join(folder, stem + "_spots.csv")
            core.write_csv(
                spots_csv,
                core.SPOT_COLUMNS,
                core.build_spot_rows(
                    table, scan.uses, converter, threshold=self.options.threshold
                ),
            )
            gamut_csv = os.path.join(folder, stem + "_gamut.csv")
            core.write_csv(gamut_csv, core.GAMUT_COLUMNS, gamut_rows)
            written.extend([spots_csv, gamut_csv])
            report.append("")
            report.append("Spot table: %s" % spots_csv)
            report.append("Gamut report: %s" % gamut_csv)

            if self.options.warnings_layer:
                added = self.add_warnings_layer(flagged, converter, dpi)
                report.append("Warnings layer: %d swatches added off-page" % added)

            report_path = os.path.join(folder, stem + "_cmyk.txt")
            written.append(report_path)
            svg_tools.write_text_report(report_path, "\n".join(report))
        finally:
            if stage and os.path.isfile(stage):
                os.remove(stage)
            shutil.rmtree(workdir, ignore_errors=True)

        self.msg(
            "Wrote %d files to %s (report: %s)"
            % (len(written), folder, os.path.basename(report_path))
        )
        if self.options.open_folder:
            svg_tools.reveal(written[0] if written else folder)

    # -- warnings layer ---------------------------------------------------- #

    def add_warnings_layer(
        self,
        flagged: List[Dict[str, str]],
        converter: core.Converter,
        dpi: float,
    ) -> int:
        """Draw the problem colours beside the page, so they are visible in-app.

        The layer sits outside the page area, so it never reaches the export.
        """
        if not flagged:
            return 0
        existing = self.svg.getElementById("crateink-cmyk-warnings")
        if existing is not None:
            existing.getparent().remove(existing)

        bbox = self.svg.get_page_bbox()
        try:
            x0 = float(bbox.right) + 20
            y0 = float(bbox.top)
        except (AttributeError, TypeError, ValueError):
            x0, y0 = 120, 0

        group = inkex.Group(id="crateink-cmyk-warnings")
        group.set("inkscape:label", "CMYK warnings")
        group.set("inkscape:groupmode", "layer")
        group.set("style", "opacity:1")

        line_height = 22
        for index, row in enumerate(flagged[:40]):
            top = y0 + index * line_height
            rect = inkex.Rectangle(
                x=str(x0), y=str(top), width="18", height="18"
            )
            rect.set("style", "fill:%s;stroke:#000000;stroke-width:0.5" % row["hex"])
            group.append(rect)

            label = inkex.TextElement(x=str(x0 + 24), y=str(top + 13))
            label.set("style", "font-size:9px;fill:#000000;stroke:none")
            label.text = "%s  dE %s  CMYK %s" % (
                row["hex"],
                row["delta_e76"],
                row["cmyk"],
            )
            group.append(label)
        self.svg.append(group)
        return min(len(flagged), 40)


if __name__ == "__main__":
    CmykExportExtension().run()

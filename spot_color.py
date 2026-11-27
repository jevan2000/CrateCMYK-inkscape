#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
spot_color.py -- name and track spot colours in an Inkscape document.

Spot colours are a document convention, not a plate system.  The names live in
a ``crateink:spot-colors`` element inside the SVG, next to a
``crateink:spot`` reference on every object that uses one.  Stock Inkscape
keeps both, so the file still opens anywhere.

Three actions, picked in the dialog:

* **Scan and build the table** -- find every solid fill/stroke, write a starter
  table into the document and a CSV next to it.
* **Apply names from the CSV** -- rename in Excel/Calc, run again, done.
* **Remove spot data** -- delete the table and every object reference.

This program is free software; you can redistribute it and/or modify it under
the terms of the GNU General Public License version 3, or (at your option) any
later version.
"""

from __future__ import annotations

import os
from typing import Dict, List, Optional

import inkex

import cmyk_core as core
import cmyk_svg as svg_tools

ACTIONS = ("scan", "apply", "clear")


class SpotColourExtension(inkex.EffectExtension):
    """Assign spot names to the document's solid colours."""

    def add_arguments(self, parser):
        # Inkscape passes the selected notebook page as --tab=<page>. Every
        # shipped extension declares it; without this line the GUI never runs.
        parser.add_argument("--tab", default="", help="Selected notebook page (ignored)")
        parser.add_argument(
            "--action",
            type=str,
            default="scan",
            choices=ACTIONS,
            help="scan: build/refresh the table; apply: read names from the CSV; "
            "clear: remove all spot data",
        )
        parser.add_argument(
            "--folder",
            type=str,
            default="",
            help="Where to write the CSV and report (blank: next to the document)",
        )
        parser.add_argument(
            "--csv-file",
            type=str,
            dest="csv_file",
            default="",
            help="Spot table CSV (blank: {document}_spots.csv in the report folder)",
        )
        parser.add_argument(
            "--overrides",
            type=str,
            default="",
            help="Rename colours without editing the CSV: #e4002b = PANTONE 185 C; "
            "#00ff00 = Spot Green",
        )
        parser.add_argument(
            "--profile",
            type=str,
            default="",
            help="Press ICC profile used to fill in the CMYK target column",
        )
        parser.add_argument(
            "--intent",
            type=str,
            default="relative",
            choices=core.INTENTS,
            help="Rendering intent for the CMYK target column",
        )
        parser.add_argument(
            "--threshold",
            type=float,
            default=6.0,
            help="Delta E above which a colour is marked out of gamut",
        )
        parser.add_argument(
            "--open-folder",
            type=inkex.Boolean,
            dest="open_folder",
            default=True,
            help="Reveal the report when the run finishes",
        )

    # -- helpers ----------------------------------------------------------- #

    def csv_path(self, folder: str) -> str:
        if self.options.csv_file:
            return os.path.abspath(
                os.path.expanduser(os.path.expandvars(self.options.csv_file))
            )
        stem = svg_tools.document_stem(self)
        return os.path.join(folder, stem + "_spots.csv")

    def converter(self) -> Optional[core.Converter]:
        """Use the chosen profile, else the first CMYK profile on the machine."""
        profile = None
        if self.options.profile:
            profile = core.open_profile(self.options.profile)
        else:
            found = core.find_cmyk_profiles(limit=1)
            profile = found[0] if found else None
        if profile is None:
            return None
        return core.Converter(profile, intent=self.options.intent)

    def overrides(self) -> Dict[str, str]:
        text = (self.options.overrides or "").replace(";", "\n")
        return core.parse_name_overrides(text)

    # -- actions ----------------------------------------------------------- #

    def effect(self):
        action = (self.options.action or "scan").strip().lower()
        if action not in ACTIONS:
            raise inkex.AbortExtension("Unknown action: %r" % action)

        if action == "clear":
            core.remove_spot_table(self.svg)
            self.report("Spot colour data", "Removed the spot table and every object reference.")
            return

        try:
            folder = svg_tools.resolve_folder(self, self.options.folder)
        except core.ColorToolError as error:
            raise inkex.AbortExtension(str(error))
        scan = svg_tools.scan_colours(self.svg)
        table = core.read_spot_table(self.svg)

        if action == "apply":
            try:
                changes = self.apply_names(table, required=True, folder=folder)
            except core.ColorToolError as error:
                raise inkex.AbortExtension(str(error))
        else:
            changes = self.apply_names(table, required=False, folder=folder)
            added = svg_tools.refresh_table_from_scan(table, scan)
            changes.append(
                "%d new colour%s added"
                % (len(added), "" if len(added) == 1 else "s")
            )

        for hex_value, name in self.overrides().items():
            spot = table.by_hex(hex_value)
            if spot:
                spot[0].name = name
                changes.append("renamed %s to %s" % (hex_value, name))
            else:
                table.add(name, hex_value)
                changes.append("added %s for %s" % (name, hex_value))

        core.write_spot_table(self.svg, table)
        tagged = svg_tools.apply_spots_to_objects(self.svg, table)

        converter = None
        profile_note = "No CMYK profile found: the CMYK column is left blank."
        try:
            converter = self.converter()
        except core.ColorToolError as error:
            if self.options.profile:
                raise inkex.AbortExtension(str(error))
            profile_note = str(error)
        if converter is not None:
            profile_note = "CMYK target from %s (%s)" % (
                converter.cmyk_profile.description or os.path.basename(
                    converter.cmyk_profile.path
                ),
                converter.intent,
            )

        csv_path = self.csv_path(folder)
        rows = core.build_spot_rows(
            table, scan.uses, converter, threshold=self.options.threshold
        )
        core.write_csv(csv_path, core.SPOT_COLUMNS, rows)

        gamut_rows = None
        if converter is not None:
            gamut_rows = core.build_gamut_rows(
                scan.uses, converter, threshold=self.options.threshold
            )

        text = [core.format_report(table, scan.uses, gamut_rows, self.options.threshold)]
        text.append("")
        text.append("Document: %s" % (self.document_path() or "(never saved)"))
        text.append("Objects carrying a spot reference: %d" % tagged)
        text.append("Colours with a gradient or pattern fill: %d" % len(scan.gradients))
        if scan.gradients:
            text.append(
                "  These cannot carry a spot name: %s"
                % ", ".join(scan.gradients[:12])
                + (" ..." if len(scan.gradients) > 12 else "")
            )
        if scan.unresolved:
            text.append(
                "Objects whose paint could not be resolved: %s"
                % ", ".join(scan.unresolved[:12])
            )
        text.append("Spot table: %s" % csv_path)
        text.append(profile_note)
        if changes:
            text.append("")
            text.extend("- " + line for line in changes)

        report_path = os.path.join(folder, svg_tools.document_stem(self) + "_spots.txt")
        svg_tools.write_text_report(report_path, "\n".join(text))
        self.msg(
            "Wrote %s and %s"
            % (os.path.basename(csv_path), os.path.basename(report_path))
        )

        if self.options.open_folder:
            svg_tools.reveal(csv_path)

    def apply_names(
        self, table: core.SpotTable, required: bool, folder: str
    ) -> List[str]:
        """Update the table from the CSV written by an earlier scan.

        ``required`` is true for the explicit *apply* action (a missing file is
        an error) and false while scanning, where picking up names someone has
        already typed into the CSV is a convenience.
        """
        csv_path = self.csv_path(folder)
        if not os.path.isfile(csv_path):
            if required:
                raise core.ColorToolError(
                    "No spot table to apply.\n\nExpected:\n%s\n\n"
                    "Run the scan action first." % csv_path
                )
            return []
        rows = core.read_csv(csv_path)

        changes: List[str] = []
        known = {spot.id for spot in table}
        for row in rows:
            spot_id = (row.get("spot_id") or "").strip()
            name = (row.get("name") or "").strip()
            hex_value = core.parse_hex(row.get("hex", ""))
            if not name and not hex_value:
                continue
            if spot_id and spot_id in known:
                spot = table.get(spot_id)
                if spot is None:
                    continue
                if name and name != spot.name:
                    spot.name = name
                    changes.append("%s is now %s" % (spot.hex, name))
                cmyk = core.parse_cmyk(row.get("cmyk", ""))
                if cmyk:
                    spot.cmyk = core.format_cmyk(cmyk)
                note = (row.get("note") or "").strip()
                if note:
                    spot.note = note
                continue
            if hex_value:
                # A row for a colour that has not been scanned yet.
                matches = table.by_hex(hex_value)
                if not matches:
                    spot = table.add(name or hex_value, hex_value)
                    changes.append("added %s for %s" % (spot.name, hex_value))
                elif name and name != matches[0].name:
                    matches[0].name = name
                    changes.append("%s is now %s" % (hex_value, name))
        return changes

    def report(self, title: str, message: str) -> None:
        """Say something to the user without failing the run."""
        try:
            folder = svg_tools.resolve_folder(self, self.options.folder)
        except core.ColorToolError:
            self.msg(message)
            return
        path = os.path.join(folder, svg_tools.document_stem(self) + "_spots.txt")
        svg_tools.write_text_report(path, "%s\n\n%s" % (title, message))
        self.msg(message)
        if self.options.open_folder:
            svg_tools.reveal(path)


if __name__ == "__main__":
    SpotColourExtension().run()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cmyk_svg.py -- Inkscape glue shared by the spot colour and CMYK export tools.

Everything that needs ``inkex`` lives here; the colour maths and the document
table format are in :mod:`cmyk_core`, which has no Inkscape dependency.

This program is free software; you can redistribute it and/or modify it under
the terms of the GNU General Public License version 3, or (at your option) any
later version.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import inkex

import cmyk_core as core

# Elements that actually paint something.  Groups and containers are skipped on
# purpose: their fill is inherited by the children, which are counted instead.
_DRAWABLE_NAMES = ("ShapeElement", "TextElement", "Image", "Use", "ForeignObject")
DRAWABLE = tuple(
    getattr(inkex, name) for name in _DRAWABLE_NAMES if hasattr(inkex, name)
)

#: Properties checked on every drawing element.
PAINT_PROPS: Tuple[str, ...] = ("fill", "stroke")


@dataclass
class ScanResult:
    """What a document contains, colour wise."""

    uses: List[core.ColorUse] = field(default_factory=list)
    gradients: List[str] = field(default_factory=list)
    unresolved: List[str] = field(default_factory=list)

    @property
    def total_objects(self) -> int:
        return sum(use.count for use in self.uses)


def _url_target_id(raw: str) -> Optional[str]:
    """``url(#g1)`` -> ``g1``."""
    if "url(" not in raw or ")" not in raw:
        return None
    inner = raw[raw.index("url(") + 4 : raw.index(")", raw.index("url("))]
    inner = inner.strip().strip("'\"")
    return inner[1:] if inner.startswith("#") else inner


def colour_of(
    element: inkex.BaseElement, prop: str = "fill"
) -> Tuple[Optional[str], Optional[str]]:
    """Return ``(hex, problem)`` for one paint property of one element.

    ``problem`` is ``"gradient"``/``"pattern"``/``"none"``/``"unknown"`` when
    there is no solid colour to report, so callers can explain the gap.
    """
    try:
        style = element.specified_style()
    except Exception:
        return None, "unknown"

    raw = style.get(prop, "none")
    raw = (raw or "").strip()
    if not raw or raw.lower() in ("none", "transparent"):
        return None, "none"

    if raw.lower().startswith("url("):
        target = _url_target_id(raw)
        kind = "gradient"
        if target:
            root = element.getroottree().getroot()
            referenced = root.getElementById(target) if root is not None else None
            if referenced is not None and "pattern" in referenced.TAG:
                kind = "pattern"
        return None, kind

    if raw.lower() == "currentcolor":
        raw = (style.get("color", "") or "").strip()
        if not raw:
            return None, "unknown"

    try:
        color = inkex.Color(raw)
    except Exception:
        return None, "unknown"

    if color.space == "none":
        return None, "none"
    if color.space == "rgba":
        red, green, blue, alpha = color.to_rgba()
        if alpha <= 0:
            return None, "none"
        return core.rgb_to_hex((red, green, blue)), None
    try:
        rgb = color.to_rgb()
    except Exception:
        return core.parse_hex(raw), "unknown"
    return core.parse_hex(str(rgb)), None


def scan_colours(svg: inkex.SvgDocumentElement) -> ScanResult:
    """Collect every distinct solid fill/stroke in the document."""
    result = ScanResult()
    uses: Dict[str, core.ColorUse] = {}

    for element in svg.iter():
        if not isinstance(element, DRAWABLE):
            continue
        element_id = element.get("id") or element.TAG.split("}")[-1]
        for prop in PAINT_PROPS:
            hex_value, problem = colour_of(element, prop)
            if hex_value is None:
                if problem in ("gradient", "pattern"):
                    label = "%s (%s)" % (element_id, problem)
                    if label not in result.gradients:
                        result.gradients.append(label)
                elif problem == "unknown":
                    if element_id not in result.unresolved:
                        result.unresolved.append(element_id)
                continue
            use = uses.setdefault(hex_value, core.ColorUse(hex_value))
            bucket = use.fill_ids if prop == "fill" else use.stroke_ids
            if element_id not in bucket:
                bucket.append(element_id)

    result.uses = core.sort_uses(uses.values())
    return result


def apply_spots_to_objects(
    svg: inkex.SvgDocumentElement, table: core.SpotTable
) -> int:
    """Write ``crateink:spot`` on every object whose paint matches a spot.

    Returns the number of objects that ended up tagged.  Objects whose paint no
    longer matches any spot lose a stale tag, so the document cannot drift away
    from the table.
    """
    by_hex: Dict[str, str] = {}
    for spot in table:
        by_hex.setdefault(spot.hex, spot.id)

    tagged = 0
    for element in svg.iter():
        if not isinstance(element, DRAWABLE):
            continue
        spot_id: Optional[str] = None
        for prop in PAINT_PROPS:
            hex_value, _problem = colour_of(element, prop)
            if hex_value and hex_value in by_hex:
                spot_id = by_hex[hex_value]
                break
        if spot_id:
            core.assign_object(element, spot_id)
            tagged += 1
        elif core.ATTR_SPOT in element.attrib:
            # The colour changed since the last run: drop the stale reference.
            del element.attrib[core.ATTR_SPOT]
    core.tidy_namespaces(svg)
    return tagged


def refresh_table_from_scan(
    table: core.SpotTable, scan: ScanResult, create: bool = True
) -> List[core.Spot]:
    """Add a spot for every colour in the scan that has none yet."""
    added: List[core.Spot] = []
    for use in scan.uses:
        if table.by_hex(use.hex):
            continue
        if not create:
            continue
        added.append(table.add(use.hex, use.hex))
    return added


def document_stem(extension: inkex.InkscapeExtension) -> str:
    """File name stem of the document, or ``"document"`` if never saved."""
    path = extension.document_path() or ""
    if path:
        return os.path.splitext(os.path.basename(path))[0]
    name = extension.svg.get("sodipodi:docname") if hasattr(extension, "svg") else ""
    if name:
        return os.path.splitext(os.path.basename(name))[0]
    return "document"


def document_folder(extension: inkex.InkscapeExtension) -> str:
    """Folder of the saved document, else the user's home directory."""
    path = extension.document_path() or ""
    if path and os.path.isdir(os.path.dirname(path)):
        return os.path.dirname(path)
    return os.path.expanduser("~")


def resolve_folder(extension: inkex.InkscapeExtension, chosen: str) -> str:
    """Honour an explicit folder, otherwise fall back to the document's own."""
    if chosen:
        folder = os.path.abspath(os.path.expanduser(os.path.expandvars(chosen)))
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as error:
            raise core.ColorToolError(
                "Cannot write to the output folder:\n%s\n\n%s" % (folder, error)
            )
        return folder
    return document_folder(extension)


def document_source_profile(svg: inkex.SvgDocumentElement) -> Optional[str]:
    """Path of the document's own ICC profile, if it declares one."""
    for element in svg.iter():
        if element.TAG.split("}")[-1] != "color-profile":
            continue
        href = (
            element.get("{http://www.w3.org/1999/xlink}href")
            or element.get("href")
            or ""
        )
        if href and not href.startswith(("http:", "https:", "data:")):
            candidate = os.path.abspath(os.path.expanduser(href))
            if os.path.isfile(candidate):
                return candidate
    return None


def write_text_report(path: str, text: str) -> str:
    """Write a plain-text report next to the other outputs."""
    folder = os.path.dirname(os.path.abspath(path))
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
        if not text.endswith("\n"):
            handle.write("\n")
    return path


def reveal(path: str) -> None:
    """Show a file or folder in the system file manager, best effort.

    Runs the helper to completion (Explorer hands off and returns in
    milliseconds) instead of leaving a child process behind, which Python 3.12
    reports as a ResourceWarning in Inkscape's message dialog.
    """
    if not path:
        return
    quiet = {
        "check": False,
        "timeout": 15,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    try:
        target = os.path.normpath(path)
        if os.name == "nt":
            if os.path.isdir(target):
                os.startfile(target)  # noqa: S606 (intentional)
            else:
                subprocess.run(
                    ["explorer", "/select," + target],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    **quiet,
                )
        elif sys.platform == "darwin":
            command = ["open"] + (["-R"] if os.path.isfile(target) else []) + [target]
            subprocess.run(command, **quiet)
        else:
            folder = target if os.path.isdir(target) else os.path.dirname(target)
            subprocess.run(["xdg-open", folder], **quiet)
    except Exception:
        # Never fail an export because a file manager is missing.
        pass

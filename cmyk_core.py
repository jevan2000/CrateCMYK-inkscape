#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cmyk_core.py -- colour maths, spot-colour storage and reports.

This module is deliberately free of any ``inkex`` import so it can be unit
tested with the bundled interpreter alone.  It needs Pillow (which ships with
Inkscape 1.4 and provides lcms2 through ``ImageCms``) and lxml.

What lives here:

* sRGB <-> Lab maths and Delta E 76, for the gamut check
* ICC profile discovery, validation and RGB -> CMYK conversion via lcms2
* the spot colour table that is stored inside the SVG document
* CSV writers/readers for the spot table and the gamut report
* CMYK TIFF / flattened CMYK PDF writers

This program is free software; you can redistribute it and/or modify it under
the terms of the GNU General Public License version 3, or (at your option) any
later version.
"""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from lxml import etree
from PIL import Image, ImageCms

# --------------------------------------------------------------------------- #
# Document convention
# --------------------------------------------------------------------------- #

#: XML namespace for everything this extension writes into a document.
NS = "https://crateink.dev/ns/spot/1"
PREFIX = "crateink"

TABLE_TAG = "{%s}spot-colors" % NS
SPOT_TAG = "{%s}spot" % NS
ATTR_SPOT = "{%s}spot" % NS
TABLE_VERSION = "1"

etree.register_namespace(PREFIX, NS)

INTENTS: Tuple[str, ...] = ("perceptual", "relative", "saturation", "absolute")
_INTENT_IDS: Dict[str, int] = {
    "perceptual": 0,
    "relative": 1,
    "saturation": 2,
    "absolute": 3,
}

# lcms flag for black point compensation; Pillow exposes it via ImageCms.Flags
# in recent versions but not everywhere, so keep the raw value as a fallback.
BPC_FLAG = getattr(
    getattr(ImageCms, "Flags", object), "BLACKPOINTCOMPENSATION", 0x2000
)


class ColorToolError(Exception):
    """Raised for anything the user needs to fix (bad profile, bad CSV...)."""


# --------------------------------------------------------------------------- #
# Small colour helpers
# --------------------------------------------------------------------------- #


def parse_hex(text: str) -> Optional[str]:
    """Return ``#rrggbb`` for a colour string, or ``None`` if it is not one.

    Accepts ``#rgb``, ``#rrggbb`` and the ``rgb(r, g, b)`` form that older
    documents sometimes use.  Anything else (``none``, ``url(#grad)``,
    ``currentColor``, named colours lcms cannot use) is rejected, which is what
    callers want: only solid colours can be given a CMYK target.
    """
    if not text:
        return None
    value = text.strip().lower()
    if value.startswith("#"):
        body = value[1:]
        if len(body) == 3:
            body = "".join(ch * 2 for ch in body)
        if len(body) != 6:
            return None
        try:
            int(body, 16)
        except ValueError:
            return None
        return "#" + body
    if value.startswith("rgb(") and value.endswith(")"):
        parts = value[4:-1].replace("%", "").split(",")
        if len(parts) != 3:
            return None
        try:
            channels = [max(0, min(255, int(round(float(p.strip()))))) for p in parts]
        except ValueError:
            return None
        return "#%02x%02x%02x" % tuple(channels)
    return None


def hex_to_rgb(value: str) -> Tuple[int, int, int]:
    """``#rrggbb`` -> ``(r, g, b)``."""
    if not value.startswith("#"):
        value = parse_hex(value) or "#000000"
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore


def rgb_to_hex(rgb: Sequence[int]) -> str:
    """``(r, g, b)`` -> ``#rrggbb``."""
    return "#%02x%02x%02x" % (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def _srgb_channel_to_linear(value: float) -> float:
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def rgb_to_lab(rgb: Sequence[int]) -> Tuple[float, float, float]:
    """sRGB (D65) to CIE Lab, D65 white point, CIE76 reference."""
    r, g, b = (_srgb_channel_to_linear(c / 255.0) for c in rgb[:3])

    x = 0.4124564 * r + 0.3575761 * g + 0.1804375 * b
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = 0.0193339 * r + 0.1191920 * g + 0.9503041 * b

    # D65 reference white
    xn, yn, zn = 0.95047, 1.0, 1.08883

    def f(t: float) -> float:
        delta = 6.0 / 29.0
        if t > delta**3:
            return t ** (1.0 / 3.0)
        return t / (3 * delta * delta) + 4.0 / 29.0

    fx, fy, fz = f(x / xn), f(y / yn), f(z / zn)
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))


def delta_e76(
    lab1: Sequence[float], lab2: Sequence[float]
) -> float:
    """CIE76 colour difference between two Lab triples."""
    return sum((a - b) ** 2 for a, b in zip(lab1, lab2)) ** 0.5


# --------------------------------------------------------------------------- #
# ICC profiles
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ProfileInfo:
    """A validated ICC profile on disk."""

    path: str
    description: str
    space: str  # "CMYK", "RGB", "GRAY", "LAB"
    icc_bytes: bytes

    @property
    def is_cmyk(self) -> bool:
        return self.space == "CMYK"


def _profile_space(profile: ImageCms.ImageCmsProfile) -> str:
    space = getattr(profile.profile, "xcolor_space", "") or ""
    return str(space).strip().upper()


def open_profile(path: str) -> ProfileInfo:
    """Open an ICC profile, raising :class:`ColorToolError` if unusable."""
    if not path:
        raise ColorToolError("No ICC profile selected.")
    path = os.path.expanduser(os.path.expandvars(path))
    if not os.path.isfile(path):
        raise ColorToolError("ICC profile not found:\n%s" % path)
    try:
        profile = ImageCms.getOpenProfile(path)
    except Exception as exc:  # Pillow raises a variety of errors here
        raise ColorToolError("Not a readable ICC profile:\n%s\n%s" % (path, exc))
    with open(path, "rb") as handle:
        icc_bytes = handle.read()
    return ProfileInfo(
        path=path,
        description=ImageCms.getProfileDescription(profile).strip(),
        space=_profile_space(profile),
        icc_bytes=icc_bytes,
    )


_SRGB_PROFILE: Optional[ImageCms.ImageCmsProfile] = None


def srgb_profile() -> ImageCms.ImageCmsProfile:
    """Cached sRGB profile object."""
    global _SRGB_PROFILE
    if _SRGB_PROFILE is None:
        _SRGB_PROFILE = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
    return _SRGB_PROFILE


def profile_search_dirs() -> List[str]:
    """Places ICC profiles are usually kept, per platform."""
    dirs: List[str] = []
    if os.name == "nt":
        windir = os.environ.get("SystemRoot", r"C:\Windows")
        dirs.append(os.path.join(windir, "System32", "spool", "drivers", "color"))
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        common = os.environ.get(
            "ProgramFiles(x86)", r"C:\Program Files (x86)"
        )
        dirs.extend(
            [
                os.path.join(program_files, "Common Files", "Adobe", "Color", "Profiles"),
                os.path.join(common, "Common Files", "Adobe", "Color", "Profiles"),
            ]
        )
        local = os.environ.get("LOCALAPPDATA")
        if local:
            dirs.append(os.path.join(local, "crateink-cmyk", "profiles"))
    else:
        dirs.extend(
            [
                "/usr/share/color/icc",
                "/usr/local/share/color/icc",
                "/Library/ColorSync/Profiles",
                os.path.expanduser("~/Library/ColorSync/Profiles"),
                os.path.expanduser("~/.local/share/color/icc"),
            ]
        )
    return [d for d in dirs if os.path.isdir(d)]


def find_cmyk_profiles(limit: int = 200) -> List[ProfileInfo]:
    """Every usable CMYK profile found in the standard locations.

    Broken or unreadable files are skipped silently; the point of this function
    is to populate a dropdown, not to police the user's system.
    """
    found: List[ProfileInfo] = []
    seen = set()
    for directory in profile_search_dirs():
        for root, _dirs, files in os.walk(directory):
            for name in sorted(files):
                if not name.lower().endswith((".icc", ".icm")):
                    continue
                path = os.path.join(root, name)
                if path.lower() in seen:
                    continue
                seen.add(path.lower())
                try:
                    info = open_profile(path)
                except ColorToolError:
                    continue
                if info.is_cmyk:
                    found.append(info)
                if len(found) >= limit:
                    return found
    return found


def find_rgb_profiles(limit: int = 50) -> List[ProfileInfo]:
    """RGB profiles (used only to honour a document's own ICC colour space)."""
    found: List[ProfileInfo] = []
    for directory in profile_search_dirs():
        for root, _dirs, files in os.walk(directory):
            for name in sorted(files):
                if not name.lower().endswith((".icc", ".icm")):
                    continue
                path = os.path.join(root, name)
                try:
                    info = open_profile(path)
                except ColorToolError:
                    continue
                if info.space == "RGB":
                    found.append(info)
                if len(found) >= limit:
                    return found
    return found


# --------------------------------------------------------------------------- #
# Conversion
# --------------------------------------------------------------------------- #


class Converter:
    """RGB -> CMYK conversion with a real ICC profile.

    Instances cache results per hex string because a document usually repeats
    the same handful of colours hundreds of times.
    """

    def __init__(
        self,
        cmyk_profile: ProfileInfo,
        source_profile: Optional[ImageCms.ImageCmsProfile] = None,
        intent: str = "relative",
        black_point_compensation: bool = True,
    ):
        if not cmyk_profile.is_cmyk:
            raise ColorToolError(
                "The selected profile is %s, not CMYK:\n%s\n\n%s"
                % (
                    cmyk_profile.space or "unknown",
                    cmyk_profile.path,
                    cmyk_profile.description,
                )
            )
        self.cmyk_profile = cmyk_profile
        self.intent = intent if intent in _INTENT_IDS else "relative"
        self.black_point_compensation = black_point_compensation
        self._dst = ImageCms.getOpenProfile(cmyk_profile.path)
        self._src = source_profile or srgb_profile()
        self._cmyk_cache: Dict[str, Tuple[float, float, float, float]] = {}
        self._lab_cache: Dict[str, Tuple[float, float, float]] = {}

    # -- lcms plumbing ----------------------------------------------------- #

    @property
    def _flags(self) -> int:
        return BPC_FLAG if self.black_point_compensation else 0

    def _convert(self, image: Image.Image, output_mode: str, reverse: bool = False):
        return ImageCms.profileToProfile(
            image,
            self._dst if reverse else self._src,
            self._src if reverse else self._dst,
            outputMode=output_mode,
            renderingIntent=_INTENT_IDS[self.intent],
            flags=self._flags,
        )

    # -- single colours ---------------------------------------------------- #

    def to_cmyk(self, hex_value: str) -> Tuple[float, float, float, float]:
        """Return ink coverage in 0..1 as ``(c, m, y, k)``."""
        key = parse_hex(hex_value) or "#000000"
        if key not in self._cmyk_cache:
            rgb = hex_to_rgb(key)
            strip = Image.new("RGB", (1, 1), rgb)
            data = list(self._convert(strip, "CMYK").getdata())[0]
            self._cmyk_cache[key] = tuple(round(channel / 255.0, 4) for channel in data)  # type: ignore
        return self._cmyk_cache[key]

    def lab(self, hex_value: str) -> Tuple[float, float, float]:
        key = parse_hex(hex_value) or "#000000"
        if key not in self._lab_cache:
            self._lab_cache[key] = rgb_to_lab(hex_to_rgb(key))
        return self._lab_cache[key]

    def round_trip_rgb(self, hex_value: str) -> Tuple[int, int, int]:
        """CMYK value back to sRGB, i.e. what the press will actually print."""
        key = parse_hex(hex_value) or "#000000"
        cmyk = Image.new(
            "CMYK",
            (1, 1),
            tuple(int(round(channel * 255)) for channel in self.to_cmyk(key)),
        )
        return tuple(list(self._convert(cmyk, "RGB", reverse=True).getdata())[0])  # type: ignore

    def delta_e(self, hex_value: str) -> float:
        """Delta E 76 introduced by converting this colour to CMYK and back."""
        key = parse_hex(hex_value) or "#000000"
        return delta_e76(self.lab(key), rgb_to_lab(self.round_trip_rgb(key)))

    # -- batches ----------------------------------------------------------- #

    def to_cmyk_many(
        self, hex_values: Sequence[str]
    ) -> List[Tuple[float, float, float, float]]:
        """Convert many colours in one lcms pass (used by the reports)."""
        return [self.to_cmyk(value) for value in hex_values]

    def to_cmyk_image(self, image: Image.Image) -> Image.Image:
        """Convert a whole RGB image to CMYK, keeping the profile attached."""
        if image.mode != "RGB":
            image = image.convert("RGB")
        return self._convert(image, "CMYK")


def format_cmyk(cmyk: Sequence[float]) -> str:
    """``(0.0, 0.98, 0.84, 0.0)`` -> ``"0 98 84 0"`` (percent, press style)."""
    return " ".join(str(int(round(channel * 100))) for channel in cmyk)


def parse_cmyk(text: str) -> Optional[Tuple[float, float, float, float]]:
    """Parse ``"0 98 84 0"`` or ``"0,0.98,0.84,0"`` into 0..1 floats."""
    if not text:
        return None
    parts = [p for p in text.replace(",", " ").replace("%", " ").split() if p]
    if len(parts) != 4:
        return None
    try:
        values = [float(p) for p in parts]
    except ValueError:
        return None
    if any(value > 1.0 for value in values):
        values = [value / 100.0 for value in values]
    if any(value < 0.0 or value > 1.0 for value in values):
        return None
    return tuple(values)  # type: ignore


# --------------------------------------------------------------------------- #
# Spot colours
# --------------------------------------------------------------------------- #


@dataclass
class Spot:
    """One named ink."""

    id: str
    name: str
    hex: str
    cmyk: str = ""
    intent: str = "relative"
    note: str = ""

    def to_element(self) -> etree._Element:
        element = etree.Element(SPOT_TAG)
        element.set("id", self.id)
        element.set("name", self.name)
        element.set("hex", self.hex)
        if self.cmyk:
            element.set("cmyk", self.cmyk)
        if self.intent:
            element.set("intent", self.intent)
        if self.note:
            element.set("note", self.note)
        return element

    @classmethod
    def from_element(cls, element: etree._Element) -> "Spot":
        return cls(
            id=element.get("id", ""),
            name=element.get("name", ""),
            hex=parse_hex(element.get("hex", "")) or "#000000",
            cmyk=element.get("cmyk", ""),
            intent=element.get("intent", "relative"),
            note=element.get("note", ""),
        )


@dataclass
class SpotTable:
    """The document's spot colour table, keyed by spot id."""

    spots: Dict[str, Spot] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.spots)

    def __iter__(self):
        return iter(self.spots.values())

    def get(self, spot_id: str) -> Optional[Spot]:
        return self.spots.get(spot_id)

    def by_hex(self, hex_value: str) -> List[Spot]:
        wanted = parse_hex(hex_value)
        if not wanted:
            return []
        return [spot for spot in self.spots.values() if spot.hex == wanted]

    def by_name(self, name: str) -> Optional[Spot]:
        lowered = (name or "").strip().casefold()
        for spot in self.spots.values():
            if spot.name.strip().casefold() == lowered:
                return spot
        return None

    def new_id(self, base: str = "spot") -> str:
        index = 1
        while "%s-%d" % (base, index) in self.spots:
            index += 1
        return "%s-%d" % (base, index)

    def add(self, name: str, hex_value: str, **kwargs) -> Spot:
        spot = Spot(id=self.new_id(), name=name, hex=parse_hex(hex_value) or "#000000", **kwargs)
        self.spots[spot.id] = spot
        return spot

    def remove(self, spot_id: str) -> None:
        self.spots.pop(spot_id, None)

    def ensure_for_hex(self, hex_value: str, name: Optional[str] = None) -> Spot:
        """Return the spot for a colour, creating it (named after the hex) if needed."""
        wanted = parse_hex(hex_value)
        if not wanted:
            raise ColorToolError("Not a solid colour: %r" % (hex_value,))
        for spot in self.by_hex(wanted):
            return spot
        return self.add(name or wanted, wanted)


def read_spot_table(root: etree._Element) -> SpotTable:
    """Read the table stored in a document, tolerating missing/corrupt data."""
    table = SpotTable()
    element = root.find(TABLE_TAG)
    if element is None:
        return table
    for child in element.findall(SPOT_TAG):
        spot = Spot.from_element(child)
        if spot.id and spot.id not in table.spots:
            table.spots[spot.id] = spot
    return table


def tidy_namespaces(root: etree._Element) -> None:
    """Declare the crateink prefix on the root and drop duplicate declarations.

    lxml writes a namespace declaration on every sibling that uses it unless an
    ancestor declares it first, which would put ``xmlns:crateink`` on every
    tagged object. Moving it to the root keeps real documents readable. Other
    prefixes are kept even when currently unused, because Inkscape expects
    ``sodipodi``/``inkscape`` to survive a round trip.
    """
    try:
        etree.cleanup_namespaces(
            root,
            top_nsmap={PREFIX: NS},
            keep_ns_prefixes=[prefix for prefix in root.nsmap if prefix],
        )
    except (AttributeError, TypeError, ValueError):
        # Serialisation will still be valid, just noisier.
        pass


def write_spot_table(root: etree._Element, table: SpotTable) -> etree._Element:
    """Create or replace the table element inside ``root``."""
    element = root.find(TABLE_TAG)
    if element is None:
        element = etree.SubElement(root, TABLE_TAG)
    else:
        for child in list(element):
            element.remove(child)
    element.set("version", TABLE_VERSION)
    for spot in table:
        element.append(spot.to_element())
    tidy_namespaces(root)
    return element


def remove_spot_table(root: etree._Element) -> None:
    """Delete the table element and every per-object reference."""
    element = root.find(TABLE_TAG)
    if element is not None:
        root.remove(element)
    for node in list(root.iter()):
        if ATTR_SPOT in node.attrib:
            del node.attrib[ATTR_SPOT]
    tidy_namespaces(root)


def objects_for_spot(root: etree._Element, spot_id: str) -> List[etree._Element]:
    """Every element that claims this spot ink."""
    return [node for node in root.iter() if node.get(ATTR_SPOT) == spot_id]


def assign_object(element: etree._Element, spot_id: Optional[str]) -> None:
    """Write (or clear) the per-object spot reference."""
    if spot_id:
        element.set(ATTR_SPOT, spot_id)
    elif ATTR_SPOT in element.attrib:
        del element.attrib[ATTR_SPOT]


# --------------------------------------------------------------------------- #
# Usage statistics
# --------------------------------------------------------------------------- #


@dataclass
class ColorUse:
    """One distinct solid colour and where it is used."""

    hex: str
    fill_ids: List[str] = field(default_factory=list)
    stroke_ids: List[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.fill_ids) + len(self.stroke_ids)

    @property
    def rgb(self) -> Tuple[int, int, int]:
        return hex_to_rgb(self.hex)


def sort_uses(uses: Iterable[ColorUse]) -> List[ColorUse]:
    """Most used first, then darkest first, so reports read naturally."""
    return sorted(
        uses,
        key=lambda use: (-use.count, sum(use.rgb), use.hex),
    )


# --------------------------------------------------------------------------- #
# CSV / reports
# --------------------------------------------------------------------------- #

SPOT_COLUMNS = [
    "spot_id",
    "name",
    "hex",
    "rgb",
    "count",
    "fill_count",
    "stroke_count",
    "cmyk",
    "delta_e76",
    "intent",
    "note",
]

GAMUT_COLUMNS = ["hex", "rgb", "count", "cmyk", "delta_e76", "status"]


def build_spot_rows(
    table: SpotTable,
    uses: Sequence[ColorUse],
    converter: Optional[Converter] = None,
    threshold: float = 6.0,
) -> List[Dict[str, str]]:
    """One CSV row per spot: name, source RGB, target CMYK, usage counts."""
    by_hex = {use.hex: use for use in uses}
    rows: List[Dict[str, str]] = []
    for spot in table:
        use = by_hex.get(spot.hex)
        cmyk = spot.cmyk
        delta = ""
        if converter is not None:
            values = converter.to_cmyk(spot.hex)
            cmyk = cmyk or format_cmyk(values)
            delta = "%.2f" % converter.delta_e(spot.hex)
        elif cmyk:
            parsed = parse_cmyk(cmyk)
            if parsed:
                cmyk = format_cmyk(parsed)
        rows.append(
            {
                "spot_id": spot.id,
                "name": spot.name,
                "hex": spot.hex,
                "rgb": "%d, %d, %d" % hex_to_rgb(spot.hex),
                "count": str(use.count if use else 0),
                "fill_count": str(len(use.fill_ids) if use else 0),
                "stroke_count": str(len(use.stroke_ids) if use else 0),
                "cmyk": cmyk,
                "delta_e76": delta,
                "intent": spot.intent,
                "note": spot.note
                or ("out of gamut" if delta and float(delta) >= threshold else ""),
            }
        )
    return rows


def build_gamut_rows(
    uses: Sequence[ColorUse],
    converter: Converter,
    threshold: float = 6.0,
) -> List[Dict[str, str]]:
    """Every used colour with its Delta E, flagged when it will shift."""
    rows: List[Dict[str, str]] = []
    for use in sort_uses(uses):
        delta = converter.delta_e(use.hex)
        rows.append(
            {
                "hex": use.hex,
                "rgb": "%d, %d, %d" % use.rgb,
                "count": str(use.count),
                "cmyk": format_cmyk(converter.to_cmyk(use.hex)),
                "delta_e76": "%.2f" % delta,
                "status": "OUT" if delta >= threshold else "ok",
            }
        )
    rows.sort(key=lambda row: -float(row["delta_e76"]))
    return rows


def write_csv(path: str, columns: Sequence[str], rows: Sequence[Dict[str, str]]) -> None:
    """Write a CSV that Excel opens without mangling accents."""
    directory = os.path.dirname(os.path.abspath(path))
    if directory and not os.path.isdir(directory):
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in columns})


def read_csv(path: str) -> List[Dict[str, str]]:
    """Read a CSV, tolerating a BOM and unknown columns."""
    if not os.path.isfile(path):
        raise ColorToolError("CSV file not found:\n%s" % path)
    with open(path, "r", newline="", encoding="utf-8-sig") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def parse_name_overrides(text: str) -> Dict[str, str]:
    """Parse ``#e4002b = PANTONE 185 C`` lines into ``{hex: name}``.

    Blank lines and lines starting with ``#`` (a comment that is not a colour)
    are ignored.  Later lines win.
    """
    mapping: Dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or "=" not in line:
            continue
        left, right = line.split("=", 1)
        left = left.strip()
        name = right.strip()
        if not name:
            continue
        hex_value = parse_hex(left)
        if not hex_value:
            continue
        mapping[hex_value] = name
    return mapping


def format_report(
    table: SpotTable,
    uses: Sequence[ColorUse],
    gamut_rows: Optional[Sequence[Dict[str, str]]] = None,
    threshold: float = 6.0,
) -> str:
    """Human-readable summary, safe to print to a terminal."""
    lines: List[str] = []
    lines.append("Spot colours")
    lines.append("------------")
    if not table.spots:
        lines.append("(none assigned)")
    for spot in sorted(table, key=lambda item: item.name.casefold()):
        uses_for_spot = [use for use in uses if use.hex == spot.hex]
        count = sum(use.count for use in uses_for_spot)
        lines.append(
            "%-28s %s  %d object%s"
            % (spot.name, spot.hex, count, "" if count == 1 else "s")
        )
        if spot.cmyk:
            lines.append("  target CMYK: %s" % spot.cmyk)
    lines.append("")
    lines.append("Distinct solid colours: %d" % len(uses))
    if gamut_rows:
        flagged = [row for row in gamut_rows if row["status"] == "OUT"]
        lines.append(
            "Colours that will shift by Delta E >= %g: %d of %d"
            % (threshold, len(flagged), len(gamut_rows))
        )
        for row in flagged[:20]:
            lines.append("  %s  dE %s  ->  CMYK %s" % (row["hex"], row["delta_e76"], row["cmyk"]))
        if len(flagged) > 20:
            lines.append("  ... and %d more (see the gamut report)" % (len(flagged) - 20))
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Raster output
# --------------------------------------------------------------------------- #


def save_cmyk_tiff(
    image: Image.Image,
    path: str,
    dpi: float = 300.0,
    icc_bytes: Optional[bytes] = None,
) -> str:
    """Save a CMYK TIFF with the press profile embedded.

    LZW keeps print-resolution pages reasonable while staying lossless.
    """
    if image.mode != "CMYK":
        raise ColorToolError("save_cmyk_tiff needs a CMYK image (got %s)" % image.mode)
    kwargs = {
        "compression": "tiff_lzw",
        "dpi": (float(dpi), float(dpi)),
    }
    if icc_bytes:
        kwargs["icc_profile"] = icc_bytes
    image.save(path, "TIFF", **kwargs)
    return path


def save_cmyk_pdf(image: Image.Image, path: str, dpi: float = 300.0) -> str:
    """Write a flattened DeviceCMYK PDF from a CMYK raster image.

    This is the honest fallback when no vector CMYK converter is available:
    text stops being text.  Callers must say so in the UI.
    """
    if image.mode != "CMYK":
        raise ColorToolError("save_cmyk_pdf needs a CMYK image (got %s)" % image.mode)
    image.save(path, "PDF", resolution=float(dpi))
    return path


def pdf_colour_spaces(path: str) -> Dict[str, int]:
    """Count the colour space markers in a PDF, for verification and reports.

    Works on the raw file, so it also sees compressed object streams only when
    they happen to be stored plainly.  Good enough to assert "this is not an
    RGB PDF" on files we generated ourselves.
    """
    with open(path, "rb") as handle:
        blob = handle.read()
    markers = {
        "/DeviceCMYK": blob.count(b"/DeviceCMYK"),
        "/DeviceRGB": blob.count(b"/DeviceRGB"),
        "DeviceCMYK": blob.count(b"DeviceCMYK"),
        "DeviceRGB": blob.count(b"DeviceRGB"),
    }
    return markers


def strip_double_ext(path: str, extension: str) -> str:
    """``art.svg`` + ``.tif`` -> ``art.tif`` (no ``art.svg.tif``)."""
    base, _ext = os.path.splitext(path)
    if not base:
        base = path
    if not extension.startswith("."):
        extension = "." + extension
    return base + extension

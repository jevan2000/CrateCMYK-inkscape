#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_visuals.py -- regenerate the README images from the sample document.

Everything here is produced from real output: the page is rendered by the
Inkscape CLI, converted through lcms with the first CMYK profile on the
machine, and the gamut numbers come from the same code path the extension uses.

    M:\\InkScape\\bin\\python.exe tools\\make_visuals.py

Optional: --profile press.icc --dpi 200 --out screenshots

The Inkscape window screenshot (screenshots/inkscape-canvas.png) cannot be
produced headlessly; it is taken by hand from the same sample document.
"""

from __future__ import annotations

import argparse
import math
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Iterable, List, Sequence, Tuple

from PIL import Image, ImageCms, ImageDraw, ImageFont

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import cmyk_core as core  # noqa: E402  (path set above)

BG = (246, 245, 242)
PANEL = (255, 255, 255)
INK = (26, 26, 26)
MUTED = (112, 110, 106)
LINE = (214, 211, 205)
OUT = (186, 32, 48)
OK = (30, 118, 72)

PROFILE_HINTS = (
    r"C:\Windows\Fonts\DejaVuSans.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial.ttf",
)
BOLD_HINTS = (
    r"C:\Windows\Fonts\DejaVuSans-Bold.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
)


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for path in BOLD_HINTS if bold else PROFILE_HINTS:
        if os.path.isfile(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def inkscape_cli() -> str:
    configured = os.environ.get("INKSCAPE_COMMAND")
    if configured and os.path.isfile(configured):
        return configured
    names = ("inkscape.com", "inkscape.exe") if os.name == "nt" else ("inkscape",)
    for name in names:
        candidate = os.path.join(os.path.dirname(sys.executable), name)
        if os.path.isfile(candidate):
            return candidate
    found = shutil.which("inkscape")
    if not found:
        raise SystemExit("Inkscape CLI not found; set INKSCAPE_COMMAND")
    return found


def render_page(svg: str, target: str, dpi: float) -> str:
    result = subprocess.run(
        [
            inkscape_cli(),
            svg,
            "--export-area-page",
            "--export-type=png",
            "--export-dpi=%s" % dpi,
            "--export-filename=%s" % target,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=600,
    )
    if result.returncode != 0 or not os.path.isfile(target):
        raise SystemExit(
            "Inkscape could not render the sample:\n%s"
            % (result.stdout or b"").decode("utf-8", "replace")[-1200:]
        )
    return target


def simulate_press(rgb: Image.Image, converter: core.Converter) -> Image.Image:
    """CMYK conversion, then back to sRGB for display on screen."""
    cmyk = converter.to_cmyk_image(rgb)
    profile = ImageCms.getOpenProfile(converter.cmyk_profile.path)
    return ImageCms.profileToProfile(
        cmyk,
        profile,
        core.srgb_profile(),
        outputMode="RGB",
        renderingIntent=1,
        flags=core.BPC_FLAG if converter.black_point_compensation else 0,
    )


def compose_comparison(
    left: Image.Image,
    right: Image.Image,
    profile_name: str,
    intent: str,
    target: str,
) -> str:
    margin, label_h, gap, footer_h = 44, 62, 36, 62
    width = margin * 2 + left.width + gap + right.width
    height = margin + label_h + left.height + footer_h
    canvas = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(canvas)

    small = font(17)
    heading = font(20, bold=True)
    left_x = margin
    right_x = margin + left.width + gap
    top = margin + label_h

    draw.text((left_x, margin + 6), "SVG, as designed", font=heading, fill=INK)
    draw.text(
        (left_x, margin + 32),
        "RGB values in the document",
        font=small,
        fill=MUTED,
    )
    draw.text((right_x, margin + 6), "After CMYK conversion", font=heading, fill=INK)
    draw.text(
        (right_x, margin + 32),
        "round-tripped back to sRGB for screen",
        font=small,
        fill=MUTED,
    )

    for image, x in ((left, left_x), (right, right_x)):
        canvas.paste(image, (x, top))
        draw.rectangle(
            [x - 1, top - 1, x + image.width, top + image.height],
            outline=LINE,
            width=1,
        )

    caption = "%s  ·  %s  ·  black point compensation" % (profile_name, intent)
    draw.text((margin, top + left.height + 20), caption, font=small, fill=MUTED)
    canvas.save(target, "PNG", optimize=True)
    return target


def sample_colours(svg_path: str) -> List[Tuple[str, int]]:
    """Distinct solid colours in the sample, ignoring gradients."""
    from lxml import etree

    with open(svg_path, "rb") as handle:
        root = etree.fromstring(handle.read())
    counts = {}
    for element in root.iter():
        style = element.get("style") or ""
        for prop in ("fill", "stroke"):
            value = None
            for part in style.split(";"):
                if ":" in part:
                    key, _, val = part.partition(":")
                    if key.strip() == prop:
                        value = val.strip()
            if value is None:
                value = element.get(prop)
            if not value:
                continue
            value = value.strip()
            if value.startswith("url(") or value.lower() in ("none", ""):
                continue
            hex_value = core.parse_hex(value)
            if hex_value:
                counts[hex_value] = counts.get(hex_value, 0) + 1
    return sorted(counts.items(), key=lambda item: -item[1])


def compose_gamut(
    rows: Sequence[dict],
    profile_name: str,
    intent: str,
    threshold: float,
    target: str,
) -> str:
    rows = list(rows)[:8]
    width, margin, row_h, header = 1180, 52, 74, 132
    height = header + row_h * max(1, len(rows)) + 56
    canvas = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(canvas)

    draw.text((margin, 34), "Gamut check", font=font(28, bold=True), fill=INK)
    draw.text(
        (margin, 74),
        "%s  ·  %s  ·  flag threshold ΔE %g" % (profile_name, intent, threshold),
        font=font(16),
        fill=MUTED,
    )

    bar_x, bar_w = 600, 300
    scale = max(10.0, math.ceil(max(float(row["delta_e76"]) for row in rows) / 10.0) * 10.0)
    top = header

    for index, row in enumerate(rows):
        y = top + index * row_h
        if index:
            draw.line([(margin, y), (width - margin, y)], fill=LINE, width=1)
        hex_value = row["hex"]
        swatch = Image.new("RGB", (46, 46), core.hex_to_rgb(hex_value))
        canvas.paste(swatch, (margin, y + 14))
        draw.rectangle(
            [margin, y + 14, margin + 45, y + 59], outline=(0, 0, 0, 40), width=1
        )

        draw.text((margin + 62, y + 12), hex_value, font=font(19, bold=True), fill=INK)
        draw.text(
            (margin + 62, y + 38),
            "CMYK %s   ·   %s object%s"
            % (
                row["cmyk"],
                row["count"],
                "" if row["count"] == "1" else "s",
            ),
            font=font(15),
            fill=MUTED,
        )

        delta = float(row["delta_e76"])
        length = int(bar_w * min(delta, scale) / scale)
        draw.rectangle(
            [bar_x, y + 26, bar_x + bar_w, y + 46], fill=(228, 225, 219)
        )
        draw.rectangle(
            [bar_x, y + 26, bar_x + max(2, length), y + 46],
            fill=core.hex_to_rgb(hex_value),
        )

        draw.text(
            (bar_x + bar_w + 16, y + 22),
            "ΔE %s" % row["delta_e76"],
            font=font(18, bold=True),
            fill=INK,
        )

        out = row["status"] == "OUT"
        label = "OUT" if out else "ok"
        pill_w = 54
        pill_x = width - margin - pill_w
        draw.rounded_rectangle(
            [pill_x, y + 22, pill_x + pill_w, y + 52],
            radius=8,
            outline=OUT if out else OK,
            width=2,
        )
        text_w = draw.textlength(label, font=font(15, bold=True))
        draw.text(
            (pill_x + (pill_w - text_w) / 2, y + 29),
            label,
            font=font(15, bold=True),
            fill=OUT if out else OK,
        )

    threshold_x = bar_x + int(bar_w * min(threshold, scale) / scale)
    for dash in range(header - 6, top + row_h * len(rows), 12):
        draw.line([(threshold_x, dash), (threshold_x, dash + 6)], fill=(120, 118, 114))
    draw.text(
        (threshold_x + 6, header - 28),
        "ΔE %g" % threshold,
        font=font(13),
        fill=MUTED,
    )

    draw.text(
        (margin, height - 38),
        "ΔE 76 from each colour's own CMYK round trip, worst first.",
        font=font(14),
        fill=MUTED,
    )
    canvas.save(target, "PNG", optimize=True)
    return target


def main(argv: Iterable[str] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="", help="CMYK ICC profile (default: first found)")
    parser.add_argument("--dpi", type=float, default=180.0)
    parser.add_argument("--out", default=os.path.join(REPO, "screenshots"))
    args = parser.parse_args(argv)

    sample = os.path.join(REPO, "sample", "spot-card.svg")
    if not os.path.isfile(sample):
        raise SystemExit("sample document missing: %s" % sample)
    os.makedirs(args.out, exist_ok=True)

    if args.profile:
        profile = core.open_profile(args.profile)
    else:
        found = core.find_cmyk_profiles(limit=1)
        if not found:
            raise SystemExit("No CMYK profile on this machine; pass --profile")
        profile = found[0]
    converter = core.Converter(profile, intent="relative")

    with tempfile.TemporaryDirectory(prefix="crateink-visuals-") as work:
        png = render_page(sample, os.path.join(work, "page.png"), args.dpi)
        with Image.open(png) as opened:
            rgb = opened.convert("RGB")
        press = simulate_press(rgb, converter)

        comparison = os.path.join(args.out, "rgb-vs-cmyk.png")
        compose_comparison(
            rgb, press, profile.description or os.path.basename(profile.path),
            converter.intent, comparison,
        )

        uses = [
            core.ColorUse(hex_value, ["x"] * count)
            for hex_value, count in sample_colours(sample)
        ]
        rows = core.build_gamut_rows(uses, converter, threshold=6.0)
        gamut = os.path.join(args.out, "gamut-check.png")
        compose_gamut(
            rows, profile.description or os.path.basename(profile.path),
            converter.intent, 6.0, gamut,
        )

    for path in (comparison, gamut):
        print("wrote %s (%d KB)" % (path, os.path.getsize(path) // 1024))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

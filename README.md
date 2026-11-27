# CMYK & Spot Colours for Inkscape

**Print colour workflow for an RGB editor.** Name your spot inks, convert through a real
ICC profile at export, and see which colours will move before the printer tells you.

![License](https://img.shields.io/badge/license-GPL--3.0-blue)
![Inkscape](https://img.shields.io/badge/Inkscape-1.4%2B-black)
![Python](https://img.shields.io/badge/Python-3.12-3776AB)

![The sample card open in Inkscape](screenshots/inkscape-canvas.png)

*`sample/spot-card.svg`: two spot inks, a gradient, a stroke and text. The ink names live
in the file, not in a layer, so they survive any editor that can open the SVG.*

Two extensions, one install:

| Menu | What it does |
|---|---|
| **Extensions → Color → Spot Colours** | Scan every solid fill/stroke, name the colours, store the table in the SVG |
| **Extensions → Export → CMYK Export** | CMYK TIFF, CMYK PDF (vector where possible), spot table and gamut report |

---

## Why

Inkscape is RGB-first. There is no CMYK document mode, no spot-colour naming, no
separation preview, and its PDF export writes `/DeviceRGB` only — verified by
decompressing the content streams of an exported file, not assumed.

That cannot be fixed from inside Inkscape, so this does the three things that *can* be
done properly, and refuses the rest:

1. **Name and track spot colours** — a document convention that survives save/reload.
2. **Convert on output** — CMYK TIFF and CMYK PDF through a real ICC profile (lcms2).
3. **Warn before it goes wrong** — every colour gets a Delta E, the ones that will shift
   are flagged, and nothing is silently "fixed".

What it does **not** do: CMYK editing, overprint, trapping, DeviceN separations, or a
separation preview. Those are stated in the dialog too, so nobody trusts it further than
it goes.

## What the conversion looks like

The artwork keeps its RGB values. The change happens at export, through the press profile
you pick:

![RGB versus converted](screenshots/rgb-vs-cmyk.png)

The saturated green is the obvious casualty; the red and blue shift too. This is the same
page converted to SWOP and back to sRGB, so it is what the press will print, not what
Inkscape shows on screen.

Every distinct colour gets a number so the decision is yours, not the converter's:

![Gamut check](screenshots/gamut-check.png)

Nothing is "fixed" automatically. If a Delta E is too high for the job, you change the ink
or accept the shift — the extension only tells you which one it is.

## Install

Copy these files into `share/inkscape/extensions/` of your Inkscape install:

```
spot_color.inx        spot_color.py
cmyk_export.inx       cmyk_export.py
cmyk_core.py          cmyk_svg.py
cmyk_engine.py        engine_manifest.json
LICENSE               THIRD_PARTY.md
```

or run, from this folder:

```powershell
.\install.ps1                 # defaults to M:\InkScape
.\install.ps1 -InkscapeRoot "C:\Program Files\Inkscape"
```

Then **restart Inkscape** — there is no hot reload.

Install check: *Extensions → Color → Spot Colours* and *Extensions → Export → CMYK Export*
should both appear.

## First run: naming spots

1. **Extensions → Color → Spot Colours**, action **Scan and build the table**, Apply.
   A spot table is written into the document and `document_spots.csv` next to it.
2. Open the CSV in Excel or Calc and type the real names in the `name` column
   (`PANTONE 185 C`). Do not change `spot_id` or `hex`.
3. Run again with action **Apply names from the CSV**. The names are now in the SVG.

Quick one-off renames without leaving Inkscape:

```
#e4002b = PANTONE 185 C; #1b3f8b = Pantone 289 C
```

Multiple colours can share one name only if they share one hex value.

### Where the names live

```xml
<svg xmlns:crateink="https://crateink.dev/ns/spot/1">
  <crateink:spot-colors version="1">
    <crateink:spot id="spot-1" name="PANTONE 185 C" hex="#e4002b"/>
  </crateink:spot-colors>
  <rect crateink:spot="spot-1" style="fill:#e4002b"/>
</svg>
```

Stock Inkscape preserves unknown namespaced elements and attributes, so the file still
opens, edits and saves anywhere. A plain-SVG export keeps them too.
`Remove spot data` deletes both the table and every object reference.

## Export

**Extensions → Export → CMYK Export** writes, into the chosen folder:

| File | What it is |
|---|---|
| `name_cmyk.tif` | CMYK TIFF, LZW, profile embedded, 300 dpi by default |
| `name_cmyk.pdf` | CMYK PDF, vector text kept, Ghostscript conversion |
| `name_cmyk-flattened.pdf` | Fallback if no engine is available: the page rasterised at the chosen dpi |
| `name_spots.csv` | Spot table: name, source RGB, target CMYK, Delta E, object counts |
| `name_gamut.csv` | Every colour with its Delta E and `OUT`/`ok` status |
| `name_cmyk.txt` | Readable summary of what happened |

Options that matter:

- **PDF mode** — `auto` uses Ghostscript when available and falls back to a flattened
  PDF (always labelled as such); `vector` refuses rather than degrade; `flattened` never
  calls out.
- **PDF/X-1a output intent** — embeds the profile as an `OutputIntent` for printers who
  ask for it. Conversion still uses your profile; a RIP is still the final judge.
- **Warnings layer** — draws swatches with hex, Delta E and CMYK values beside the page.
  It sits outside the page area, so it never reaches the export. Delete it when done.

Transparency has no CMYK equivalent, so it is flattened onto white paper. A flattened
PDF has no vector text; the report says when that happened.

## The colour engine

A vector CMYK PDF needs Ghostscript: no other free tool does it, and Pillow/MuPDF can
only rasterise. The extension therefore ships a pinned build manifest and installs it
for you on first use:

1. Any engine you point it at is used first.
2. Then a `tools/gs` folder next to the extension (offline / managed installs).
3. Then a previously downloaded copy in `%LOCALAPPDATA%\crateink-cmyk\gs`.
4. Then `PATH`, the usual install directories and the Windows registry.
5. If nothing is found and *Download the verified engine automatically* is ticked, the
   pinned build is downloaded, **SHA-256 checked**, and unpacked into the per-user
   folder with 7-Zip — no administrator prompt. Without 7-Zip, Windows asks for
   permission once.

The download is ~62 MB and is cached; it is not repeated.

## Command line

Everything the dialog does can be scripted with the Inkscape CLI:

```powershell
# name colours + write the CSV
M:\InkScape\bin\python.exe spot_color.py --action=scan --folder=out poster.svg > named.svg

# export a CMYK TIFF and a vector CMYK PDF
M:\InkScape\bin\python.exe cmyk_export.py --tiff=true --pdf=true --dpi=300 --folder=out poster.svg > poster.svg
```

`--profile=path\to\press.icc`, `--intent=perceptual|relative|saturation|absolute`,
`--pdf-mode=auto|vector|flattened`, `--pdf-x=true`, `--threshold=6`.

## Tests

The test harness that ships with Inkscape is used, so the tests run against the real
1.4 API and a real CLI:

```powershell
$env:PYTHONPATH='M:\InkScape\share\inkscape\extensions'
M:\InkScape\bin\python.exe -m unittest discover -s . -p "test_*.py" -v
```

They cover the things that actually break:

- two spot names survive a save and a **stock Inkscape** plain-SVG round trip
- object counts match the CSV, gradients are excluded and reported
- `#00ff00` is flagged out of gamut, near-neutral colours are not
- the TIFF really is CMYK with an embedded profile at the requested dpi
- the PDF really is `/DeviceCMYK` with no `/DeviceRGB`, and text is still text
- a missing engine fails loudly in `vector` mode and degrades honestly in `auto`
- the PDF/X output intent is present

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| No CMYK profile found | No CMYK `.icc`/`.icm` in the system colour folder. Point *Colour → CMYK ICC profile* at your printer's file. The engine's own `default_cmyk.icc` is used as a last resort. |
| "A vector CMYK PDF needs Ghostscript" | Engine not found and auto-install is off. Install Ghostscript, or set the path, or switch PDF mode to `flattened`. |
| Download fails with a certificate error | The extension uses certifi for CA certificates; if your network inspects TLS, download the engine manually and set `tools/gs`. |
| PDF text looks like an image | You got the flattened fallback. Read `name_cmyk.txt` — it says which lane ran. |
| Colours look wrong in a viewer | Viewers ignore output intents. Judge in Acrobat with Output Preview, or trust the RIP. |
| Extension does not appear | Restart Inkscape; check the `.inx` is in `share/inkscape/extensions/`; run Inkscape from a terminal to see parse errors. |

## Limits, plainly

- There is no CMYK document mode. The SVG stays RGB; conversion happens at export.
- Spot colours are a naming convention, not a plate system. No DeviceN, no Separation.
- No overprint, no trapping.
- Proofing on screen is approximate. Proof the exported PDF with the printer's RIP.
- Multi-page documents export the current page only; batch page export is a separate
  piece of work.

## Layout

```
spot_color.inx/.py      UI + assignment, scan/apply/clear
cmyk_export.inx/.py     export, reports, optional warnings layer
cmyk_core.py            colour maths, spot table, CSV, TIFF/PDF writers (no inkex)
cmyk_svg.py             paint resolution, document helpers (inkex)
cmyk_engine.py          engine discovery, verified download, Ghostscript calls
engine_manifest.json    pinned build + SHA-256
test_cmyk_core.py       maths, table, CSV, output files
test_spot_color.py      scan/apply/clear, round-trip through stock Inkscape
test_cmyk_export.py     TIFF/PDF/reports, engine fallbacks
test_cmyk_engine.py     discovery, argument building, manifest
test_inx_parity.py      the .inx widgets and the argument parser must agree
install.ps1             copy into an Inkscape install
sample/spot-card.svg    the document the README images are made from
tools/make_visuals.py   regenerate rgb-vs-cmyk.png and gamut-check.png
screenshots/            README images
```

The two generated images come from the real pipeline. After changing the sample or the
colour code:

```powershell
M:\InkScape\bin\python.exe tools\make_visuals.py
```

`screenshots/inkscape-canvas.png` is a window capture, so it is refreshed by hand.

## Licence

GPL-3.0-or-later. Ghostscript is AGPL-3.0 and is invoked as a separate process; see
[THIRD_PARTY.md](THIRD_PARTY.md).

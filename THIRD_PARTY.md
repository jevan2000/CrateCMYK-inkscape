# Third-party components

The extension itself is GPL-3.0-or-later. It calls other software; it does not
bundle their source.

## Ghostscript (colour engine, downloaded at runtime)

- **What for:** the only reliable free converter from an RGB PDF to a vector
  CMYK PDF. Inkscape's own PDF export is RGB only.
- **Licence:** GNU AGPL-3.0-or-later.
- **How it is used:** launched as a separate executable with `subprocess`. No
  code is linked into the extension, so the extension stays GPL-3.
- **Where it comes from:** the exact build, version, URL and SHA-256 are pinned
  in `engine_manifest.json`. The download is verified before anything is
  unpacked or run.
- **Source:** <https://github.com/ArtifexSoftware/ghostpdl-downloads>
- **Why the download exists:** the official Windows installer requires
  administrator rights. Where 7-Zip is available the extension unpacks it into
  a per-user folder instead, so no UAC prompt appears. Without 7-Zip you will
  be asked for permission once, or you can install Ghostscript yourself.

If you redistribute this extension together with a Ghostscript build you must
also comply with the AGPL for that build (include the licence and a source
offer). Downloading it at runtime, as this extension does, keeps the two
separate.

## Python libraries

These ship inside Inkscape 1.4; the extension uses them, it does not vendor them:

| Library | Used for | Licence |
|---|---|---|
| Pillow (`PIL`, `ImageCms`) | TIFF/PDF writing, lcms2 colour conversion | HPND |
| LittleCMS 2 (via Pillow) | ICC transforms | MIT |
| lxml | reading/writing the SVG spot table | BSD-3-Clause |
| certifi | CA bundle for the engine download | MPL-2.0 |
| Inkex (Inkscape) | extension framework | GPL-2.0-or-later |

## Colour profiles

No ICC profile is bundled. The extension uses the first CMYK profile it finds
(usually the one in `C:\Windows\System32\spool\drivers\color`), a profile you
pick, or the `default_cmyk.icc` that ships inside Ghostscript. Press profiles
are supplied by your printer and are usually licensed to you, not
redistributable, which is why they are never copied into this repository.

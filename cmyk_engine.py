#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cmyk_engine.py -- locating and acquiring a vector CMYK conversion engine.

Inkscape's own PDF export is RGB only (Cairo's PDF surface has no CMYK
support), so a real CMYK PDF has to be converted by something else.  The only
reliable free converter is Ghostscript, which is invoked here as a separate
process.  Nothing is linked against it, which keeps licensing simple.

Three ways an engine can be found, in order:

1. an explicit path the user typed in the dialog
2. ``tools/gs`` shipped next to the extension (offline / managed installs)
3. the system: ``PATH``, the usual install directories, the Windows registry

If none is found, :func:`install_ghostscript` downloads the build pinned in
``engine_manifest.json``, checks its SHA-256 and installs it into a per-user
directory.  That is the "all in one" path: one click, no admin rights.

This program is free software; you can redistribute it and/or modify it under
the terms of the GNU General Public License version 3, or (at your option) any
later version.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
import urllib.request
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence

from cmyk_core import ColorToolError

ENGINE_DIR_NAME = "gs"
MANIFEST_NAME = "engine_manifest.json"

EXE_NAMES: Sequence[str] = ("gswin64c", "gswin32c", "gs")

ProgressFn = Optional[Callable[[str], None]]


def _say(progress: ProgressFn, message: str) -> None:
    if progress is not None:
        progress(message)


# --------------------------------------------------------------------------- #
# Locations
# --------------------------------------------------------------------------- #


def extension_dir() -> str:
    """Directory this module lives in (where the .inx files are)."""
    return os.path.dirname(os.path.abspath(__file__))


def platform_key() -> str:
    """A stable key for the manifest, e.g. ``windows-x64``."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64", "x64"):
        machine = "x64"
    elif machine in ("arm64", "aarch64"):
        machine = "arm64"
    elif machine in ("i386", "i686", "x86"):
        machine = "x86"
    if system == "windows":
        return "windows-" + machine
    if system == "darwin":
        return "macos-" + machine
    return "linux-" + machine


def user_engine_dir() -> str:
    """Per-user cache directory for a downloaded engine (never needs admin)."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    elif platform.system() == "Darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "crateink-cmyk", ENGINE_DIR_NAME)


def load_manifest() -> Dict:
    """Read the pinned build manifest shipped with the extension."""
    path = os.path.join(extension_dir(), MANIFEST_NAME)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def manifest_entry(key: Optional[str] = None) -> Optional[Dict]:
    """The manifest entry for this platform, if one is pinned."""
    manifest = load_manifest()
    engines = manifest.get("engines", {})
    return engines.get(key or platform_key())


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #


@dataclass
class EngineInfo:
    """A usable Ghostscript executable."""

    path: str
    version: str
    source: str  # "manual", "bundled", "system", "downloaded"

    def __str__(self) -> str:
        return "%s (%s, %s)" % (self.path, self.version, self.source)


def _probe(executable: str) -> Optional[str]:
    """Run ``-version`` and return the version string, or ``None``."""
    if not executable or not os.path.isfile(executable):
        return None
    try:
        result = subprocess.run(
            [executable, "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=20,
            env=environment_for(executable),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (result.stdout or b"").decode("utf-8", "replace").strip()
    if result.returncode != 0 or not text:
        return None
    # Ghostscript prints "10.08.0" or "GPL Ghostscript 10.08.0 (2025-...)"
    first = text.splitlines()[0]
    for token in first.replace("(", " ").split():
        if token[:1].isdigit() and token.count(".") >= 1:
            return token.rstrip(",;")
    return first[:40]


def _exe_path(directory: str) -> Optional[str]:
    """Find a Ghostscript console executable inside a directory."""
    for name in EXE_NAMES:
        candidates = (name + ".exe", name)
        for relative in candidates + tuple(os.path.join("bin", item) for item in candidates):
            candidate = os.path.join(directory, relative)
            if os.path.isfile(candidate):
                return candidate
    return None


def library_dir(executable: str) -> Optional[str]:
    """Ghostscript's ``lib`` directory, for installs outside the usual path.

    A tree unpacked from the Windows installer does not know where its own
    ``lib`` folder is, so ``GS_LIB`` has to be set when it runs.
    """
    base = os.path.dirname(os.path.abspath(executable))
    for candidate in (base, os.path.dirname(base)):
        lib = os.path.join(candidate, "lib")
        if os.path.isfile(os.path.join(lib, "gs_init.ps")):
            return lib
    return None


def environment_for(executable: str) -> Dict[str, str]:
    """Environment for running Ghostscript from an arbitrary location."""
    env = dict(os.environ)
    lib = library_dir(executable)
    if lib:
        env["GS_LIB"] = lib
    return env


def bundled_cmyk_profile(executable: str) -> Optional[str]:
    """Ghostscript ships default_cmyk.icc; use it when nothing else exists."""
    base = os.path.dirname(os.path.abspath(executable))
    for candidate in (base, os.path.dirname(base)):
        path = os.path.join(candidate, "iccprofiles", "default_cmyk.icc")
        if os.path.isfile(path):
            return path
    return None



def _windows_registry_dirs() -> List[str]:
    """Install directories recorded by the Ghostscript installer."""
    dirs: List[str] = []
    if os.name != "nt":
        return dirs
    try:
        import winreg  # noqa: WPS433 (Windows only)
    except ImportError:
        return dirs
    keys = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\GPL Ghostscript"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\GPL Ghostscript"),
    )
    for hive, path in keys:
        try:
            with winreg.OpenKey(hive, path) as root:
                index = 0
                while True:
                    try:
                        name = winreg.EnumKey(root, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        with winreg.OpenKey(root, name) as version_key:
                            dll, _kind = winreg.QueryValueEx(version_key, "GS_DLL")
                            if dll:
                                dirs.append(os.path.dirname(dll))
                    except OSError:
                        continue
        except OSError:
            continue
    return dirs


def _common_dirs() -> List[str]:
    """Well-known install locations, checked without touching the registry."""
    dirs: List[str] = []
    if os.name == "nt":
        for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_name)
            if not base or not os.path.isdir(base):
                continue
            try:
                for name in sorted(os.listdir(base), reverse=True):
                    if name.lower().startswith("gs"):
                        dirs.append(os.path.join(base, name))
            except OSError:
                continue
    else:
        dirs.extend(["/usr/local/bin", "/usr/bin", "/opt/local/bin", "/opt/homebrew/bin"])
    return dirs


def find_ghostscript(
    explicit_path: str = "", progress: ProgressFn = None
) -> Optional[EngineInfo]:
    """Locate a usable Ghostscript, or return ``None``."""
    # 1. what the user typed (file or directory)
    if explicit_path:
        candidate = os.path.expanduser(os.path.expandvars(explicit_path.strip('"')))
        if os.path.isdir(candidate):
            candidate = _exe_path(candidate) or ""
        if candidate and os.path.isfile(candidate):
            version = _probe(candidate)
            if version:
                return EngineInfo(candidate, version, "manual")
            _say(progress, "Ignoring %s: it does not report a version." % candidate)

    # 2. shipped next to the extension
    bundled_dir = os.path.join(extension_dir(), "tools", ENGINE_DIR_NAME)
    if os.path.isdir(bundled_dir):
        candidate = _exe_path(bundled_dir)
        if candidate:
            version = _probe(candidate)
            if version:
                return EngineInfo(candidate, version, "bundled")

    # 3. downloaded earlier into the per-user directory
    cache = user_engine_dir()
    if os.path.isdir(cache):
        candidate = _exe_path(cache)
        if candidate:
            version = _probe(candidate)
            if version:
                return EngineInfo(candidate, version, "downloaded")

    # 4. PATH
    for name in EXE_NAMES:
        for suffix in (".exe", ""):
            found = shutil.which(name + suffix)
            if found:
                version = _probe(found)
                if version:
                    return EngineInfo(found, version, "system")

    # 5. TLAs and known directories
    for directory in _windows_registry_dirs() + _common_dirs():
        candidate = _exe_path(directory)
        if candidate:
            version = _probe(candidate)
            if version:
                return EngineInfo(candidate, version, "system")
    return None


# --------------------------------------------------------------------------- #
# Acquisition
# --------------------------------------------------------------------------- #


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ssl_context():
    """A verifying TLS context with a usable CA bundle.

    The Python bundled with Inkscape has no system CA path on Windows, so
    without certifi every HTTPS download fails verification.
    """
    import ssl

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _download(url: str, destination: str, progress: ProgressFn = None) -> str:
    """Download to ``destination`` and return the SHA-256 of what arrived."""
    digest = hashlib.sha256()
    _say(progress, "Downloading the colour engine: %s" % url)
    request = urllib.request.Request(url, headers={"User-Agent": "crateink-cmyk"})
    with urllib.request.urlopen(
        request, timeout=120, context=_ssl_context()
    ) as response, open(destination, "wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        received = 0
        while True:
            chunk = response.read(1024 * 256)
            if not chunk:
                break
            handle.write(chunk)
            digest.update(chunk)
            received += len(chunk)
            if progress and total:
                progress(
                    "Downloading the colour engine: %d%% (%d of %d MB)"
                    % (100 * received // total, received // 1048576, total // 1048576)
                )
    return digest.hexdigest()


def find_7zip() -> Optional[str]:
    """Locate 7-Zip, which can unpack the NSIS installer without admin rights."""
    names = ("7z.exe", "7za.exe")
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    candidates: List[str] = []
    for env_name in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(os.path.join(base, "7-Zip", "7z.exe"))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(os.path.join(local, "Programs", "7-Zip", "7z.exe"))
    candidates.append(os.path.join(extension_dir(), "tools", "7z.exe"))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return None


def install_ghostscript(
    progress: ProgressFn = None,
    target_dir: Optional[str] = None,
    entry: Optional[Dict] = None,
) -> EngineInfo:
    """Download, verify and install the pinned engine for this platform.

    The Windows installer demands administrator rights, so this prefers to
    unpack it with 7-Zip into a per-user folder instead - no prompt, no admin.
    Without 7-Zip the installer is run normally and Windows asks the user once.

    Raises :class:`ColorToolError` with a readable message on any failure; the
    caller is expected to surface that to the user rather than crash.
    """
    entry = entry or manifest_entry()
    if not entry:
        raise ColorToolError(
            "No automatic installer is pinned for this platform (%s).\n\n"
            "Install Ghostscript from ghostscript.com, then enter the path to "
            "gswin64c.exe (or run: gs) in the Colour engine field."
            % platform_key()
        )
    url = entry.get("url", "")
    expected = (entry.get("sha256") or "").lower()
    kind = entry.get("kind", "")
    if not url or not expected:
        raise ColorToolError(
            "The engine manifest is incomplete (missing URL or checksum)."
        )

    target = os.path.abspath(os.path.expanduser(target_dir or user_engine_dir()))
    existing = _exe_path(target) if os.path.isdir(target) else None
    if existing:
        version = _probe(existing)
        if version:
            return EngineInfo(existing, version, "downloaded")

    os.makedirs(target, exist_ok=True)
    temp_dir = tempfile.mkdtemp(prefix="crateink-gs-")
    archive = os.path.join(temp_dir, os.path.basename(url) or "engine.bin")
    try:
        actual = _download(url, archive, progress)
        if actual.lower() != expected:
            raise ColorToolError(
                "The downloaded engine failed its checksum, so it was not installed.\n\n"
                "expected %s\nreceived %s\n\n"
                "This usually means the download was interrupted or the release "
                "changed. Try again, or install Ghostscript manually."
                % (expected, actual)
            )

        if kind == "zip":
            import zipfile

            _say(progress, "Checksum verified. Unpacking to %s" % target)
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(target)
            executable = _exe_path(target)
            if not executable:
                raise ColorToolError(
                    "The downloaded archive did not contain a Ghostscript executable."
                )
        elif kind == "nsis":
            seven_zip = find_7zip()
            if seven_zip:
                _say(progress, "Checksum verified. Unpacking to %s" % target)
                result = subprocess.run(
                    [seven_zip, "x", archive, "-o" + target, "-y"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=900,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                output = (result.stdout or b"").decode("utf-8", "replace")
                executable = _exe_path(target)
                if result.returncode != 0 or not executable:
                    raise ColorToolError(
                        "7-Zip could not unpack the colour engine (exit code %s).\n\n%s"
                        % (result.returncode, output[-1500:])
                    )
            else:
                # No unpacker: let the installer run. Windows will ask for
                # permission once; that is the only unavoidable prompt.
                _say(
                    progress,
                    "Checksum verified. Windows will ask for permission to install "
                    "the colour engine - choose Yes.",
                )
                subprocess.run(
                    [archive, "/S"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=600,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                executable = _exe_path(target) or ""
                if not executable:
                    found = find_ghostscript(progress=progress)
                    if not found:
                        raise ColorToolError(
                            "The engine installer did not complete.\n\n"
                            "Approve the Windows permission prompt and run again, "
                            "or install Ghostscript from ghostscript.com and point "
                            "the extension at gswin64c.exe."
                        )
                    executable = found.path
        else:
            raise ColorToolError("Unknown installer kind: %r" % (kind,))

        version = _probe(executable)
        if not version:
            raise ColorToolError(
                "The engine was installed to %s but does not run.\n"
                "Install Ghostscript manually and point the extension at it." % target
            )
        _say(progress, "Colour engine ready: Ghostscript %s" % version)
        return EngineInfo(executable, version, "downloaded")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Conversion
# --------------------------------------------------------------------------- #

_INTENT_IDS = {"perceptual": 0, "relative": 1, "saturation": 2, "absolute": 3}

_PDFX_DEF = """%!
% Generated by the crateink CMYK tools. Modelled on Ghostscript's own
% PDFX_def.ps, with the profile path supplied by the extension.
[ /Title ({title})
  /GTS_PDFXVersion (PDF/X-1a:2001)
  /Trapped /False
  /DOCINFO pdfmark

[/_objdef {{icc_PDFX}} /type /stream /OBJ pdfmark
[{{icc_PDFX}} << /N 4 >> /PUT pdfmark
[{{icc_PDFX}} ({profile}) (r) file /PUT pdfmark

[/_objdef {{OutputIntent_PDFX}} /type /dict /OBJ pdfmark
[{{OutputIntent_PDFX}} <<
  /Type /OutputIntent
  /S /GTS_PDFX
  /OutputCondition (Commercial and specialty printing)
  /OutputConditionIdentifier ({condition})
  /RegistryName (http://www.color.org)
  /Info (Converted by crateink CMYK tools)
  /DestOutputProfile {{icc_PDFX}}
>> /PUT pdfmark
[{{Catalog}} << /OutputIntents [ {{OutputIntent_PDFX}} ] >> /PUT pdfmark
"""


def _clean_pdf_string(value: str) -> str:
    """Escape a value for use inside a PDF PostScript literal string."""
    return value.replace("\\", "/").replace("(", "").replace(")", "")


def build_gs_args(
    source_pdf: str,
    target_pdf: str,
    profile_path: str,
    intent: str = "relative",
    black_point_compensation: bool = True,
    pdf_x: bool = False,
    extra_inputs: Sequence[str] = (),
) -> List[str]:
    """The Ghostscript command line for a CMYK conversion.

    Split out from :func:`convert_pdf_to_cmyk` so it can be asserted in tests
    without a Ghostscript installation.
    """
    args = [
        "-dBATCH",
        "-dNOPAUSE",
        "-dSAFER",
        # SAFER blocks reading the profile because it arrives as an option
        # value rather than a file argument, so permit that one path.
        "--permit-file-read=%s" % profile_path,
        "-sDEVICE=pdfwrite",
        "-dPDFSETTINGS=/prepress",
        # PDF/X-1a is PDF 1.3; a plain CMYK PDF keeps 1.4 for transparency.
        "-dCompatibilityLevel=%s" % ("1.3" if pdf_x else "1.4"),
        "-dAutoRotatePages=/None",
        "-sColorConversionStrategy=CMYK",
        "-dProcessColorModel=/DeviceCMYK",
        "-dOverrideICC=true",
        "-dEmbedAllFonts=true",
        "-dSubsetFonts=true",
        "-sOutputICCProfile=%s" % profile_path,
        "-dRenderIntent=%d" % _INTENT_IDS.get(intent, 1),
        "-dBlackPtComp=%d" % (1 if black_point_compensation else 0),
    ]
    if pdf_x:
        args.append("-dPDFX")
    args.append("-sOutputFile=%s" % target_pdf)
    # The PDF/X definition file has to be read *before* the input document.
    args.extend(extra_inputs)
    args.append(source_pdf)
    return args


def convert_pdf_to_cmyk(
    source_pdf: str,
    target_pdf: str,
    profile_path: str,
    engine: EngineInfo,
    intent: str = "relative",
    black_point_compensation: bool = True,
    pdf_x: bool = False,
    condition: str = "",
    title: str = "",
) -> str:
    """Convert an RGB PDF to a CMYK PDF, in place of Inkscape's exporter.

    ``pdf_x`` adds a PDF/X-1a output intent built from the chosen profile.  A
    def file is generated next to the output and removed afterwards; the ICC
    bytes are embedded by Ghostscript via ``-sOutputICCProfile``.
    """
    if not os.path.isfile(source_pdf):
        raise ColorToolError("Nothing to convert: %s" % source_pdf)
    work_dir = tempfile.mkdtemp(prefix="crateink-cmyk-")
    try:
        extra_inputs: List[str] = []
        if pdf_x:
            def_file = os.path.join(work_dir, "pdfx_def.ps")
            with open(def_file, "w", encoding="latin-1") as handle:
                handle.write(
                    _PDFX_DEF.format(
                        title=_clean_pdf_string(title or os.path.basename(target_pdf)),
                        condition=_clean_pdf_string(condition or "Custom CMYK"),
                        profile=_clean_pdf_string(
                            os.path.abspath(profile_path).replace("\\", "/")
                        ),
                    )
                )
            extra_inputs.append(def_file)

        args = build_gs_args(
            source_pdf,
            target_pdf,
            profile_path,
            intent=intent,
            black_point_compensation=black_point_compensation,
            pdf_x=pdf_x,
            extra_inputs=extra_inputs,
        )

        result = subprocess.run(
            [engine.path] + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=1800,
            env=environment_for(engine.path),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        output = (result.stdout or b"").decode("utf-8", "replace")
        if result.returncode != 0 or not os.path.isfile(target_pdf):
            raise ColorToolError(
                "Ghostscript could not convert the PDF (exit code %s).\n\n%s"
                % (result.returncode, output[-2000:])
            )
        return target_pdf
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def describe_engine(engine: Optional[EngineInfo]) -> str:
    """One line for the report file and the UI."""
    if not engine:
        return "No Ghostscript found: PDF output will be flattened at the chosen DPI."
    return "Ghostscript %s (%s)" % (engine.version, engine.source)

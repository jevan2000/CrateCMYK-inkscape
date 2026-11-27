<#
.SYNOPSIS
    Install the crateink CMYK / spot colour extensions into Inkscape.

.DESCRIPTION
    Copies the extension files into share/inkscape/extensions and nothing else.
    Shipped Inkscape files are never modified. Restart Inkscape afterwards.

.EXAMPLE
    .\install.ps1

.EXAMPLE
    .\install.ps1 -InkscapeRoot "C:\Program Files\Inkscape"
#>
[CmdletBinding()]
param(
    [string]$InkscapeRoot = ""
)

$ErrorActionPreference = "Stop"

$files = @(
    "spot_color.inx",
    "spot_color.py",
    "cmyk_export.inx",
    "cmyk_export.py",
    "cmyk_core.py",
    "cmyk_svg.py",
    "cmyk_engine.py",
    "engine_manifest.json"
)

function Find-InkscapeRoot {
    $candidates = @()
    if ($InkscapeRoot) { $candidates += $InkscapeRoot }
    $candidates += @(
        "M:\InkScape",
        (Join-Path $env:ProgramFiles "Inkscape"),
        (Join-Path ${env:ProgramFiles(x86)} "Inkscape")
    )
    $command = Get-Command inkscape -ErrorAction SilentlyContinue
    if ($command) { $candidates += (Split-Path (Split-Path $command.Source -Parent) -Parent) }
    foreach ($candidate in $candidates) {
        if (-not $candidate) { continue }
        $extensions = Join-Path $candidate "share\inkscape\extensions"
        if (Test-Path $extensions) { return $candidate }
    }
    return $null
}

$root = Find-InkscapeRoot
if (-not $root) {
    throw "Inkscape not found. Pass -InkscapeRoot 'C:\Program Files\Inkscape'."
}

$target = Join-Path $root "share\inkscape\extensions"
Write-Host "Inkscape:  $root"
Write-Host "Extensions: $target"

$missing = @()
foreach ($file in $files) {
    $source = Join-Path $PSScriptRoot $file
    if (-not (Test-Path $source)) { $missing += $file }
}
if ($missing.Count -gt 0) {
    throw "Missing source files: $($missing -join ', ')"
}

foreach ($file in $files) {
    Copy-Item (Join-Path $PSScriptRoot $file) (Join-Path $target $file) -Force
    Write-Host "  copied $file"
}

# Stale bytecode from an older build can shadow a fixed module.
Get-ChildItem $target -Filter "__pycache__" -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -like "*crateink*" } |
    ForEach-Object { Remove-Item $_.FullName -Recurse -Force }

Write-Host ""
Write-Host "Installed. Restart Inkscape, then check:"
Write-Host "  Extensions > Color > Spot Colours"
Write-Host "  Extensions > Export > CMYK Export"

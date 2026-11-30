[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
. "$PSScriptRoot\hash_utils.ps1"
$root = Split-Path -Parent $PSScriptRoot
$vendor = Join-Path $root "vendor\harness2-src"
$manifest = Join-Path $vendor "MANIFEST.sha256"

if (-not (Test-Path $manifest)) {
    throw "Vendor manifest not found at $manifest"
}

$failed = @()
$listed = @{}
foreach ($line in Get-Content $manifest) {
    if (-not $line.Trim()) { continue }
    $parts = $line -split '\s+', 2
    if ($parts.Count -ne 2) {
        $failed += "malformed line: $line"
        continue
    }
    $expected = $parts[0].ToLowerInvariant()
    $relative = $parts[1].Trim()
    if ($relative.StartsWith("./")) { $relative = $relative.Substring(2) }
    $listed[$relative.ToLowerInvariant()] = $true
    $path = Join-Path $vendor ($relative -replace '/', '\')
    if (-not (Test-Path $path)) {
        $failed += "missing: $relative"
        continue
    }
    $actual = Get-Sha256Hex -Path $path
    if ($actual -ne $expected) {
        $failed += "mismatch: $relative"
    }
}

# Bidirectional: manifest -> disk alone lets files ADDED to the "pinned unmodified"
# vendor tree pass integrity and ship (build_engine --add-data copies the whole dir).
# Enumerate disk and require every real source file to be listed.
$vendorFull = (Resolve-Path -LiteralPath $vendor).Path
foreach ($file in @(Get-ChildItem -LiteralPath $vendorFull -Recurse -File |
        Where-Object { $_.Name -ne "MANIFEST.sha256" })) {
    $rel = $file.FullName.Substring($vendorFull.Length + 1) -replace '\\', '/'
    if ($listed.ContainsKey($rel.ToLowerInvariant())) { continue }
    if ($file.Extension -eq ".pyc" -or $rel -match '(^|/)(__pycache__|\.git)(/|$)') {
        # Bytecode dropped by local test runs; build_engine prunes it before packaging.
        Write-Host "warning: unpinned bytecode in vendor tree: $rel" -ForegroundColor Yellow
        continue
    }
    $failed += "untracked file in vendor tree (not in MANIFEST.sha256): $rel"
}

if ($failed.Count -gt 0) {
    $failed | ForEach-Object { Write-Host $_ -ForegroundColor Red }
    exit 1
}
Write-Host "vendor integrity: OK"

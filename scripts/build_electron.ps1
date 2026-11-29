[CmdletBinding()]
param(
    [string]$ElectronMirror = "",
    [string]$BuilderMirror = "",
    # PRD v0.6: the install-free portable exe is the required desktop artifact;
    # the NSIS installer is optional. -PortableOnly skips NSIS entirely.
    [switch]$PortableOnly
)

$ErrorActionPreference = "Stop"
. "$PSScriptRoot\hash_utils.ps1"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$engine = Join-Path $root "dist\morphd-engine.exe"
if (-not (Test-Path $engine)) {
    throw "Missing $engine. Run scripts\build_engine.ps1 first."
}
$resourceEngine = Join-Path $root "consumer\electron\resources\engine"
New-Item -ItemType Directory -Force -Path $resourceEngine | Out-Null
$resourceBinary = Join-Path $resourceEngine "morphd-engine.exe"
Copy-Item $engine $resourceBinary -Force
# .NET-based hash (Get-Sha256Hex) — no dependency on the Microsoft.PowerShell.Utility
# module, which can be absent in constrained environments.
$engineHash = Get-Sha256Hex -Path $resourceBinary
Set-Content -Path (Join-Path $resourceEngine "SHA256SUMS") -Value "$engineHash  morphd-engine.exe" -Encoding ascii

$release = Join-Path $root "consumer\electron\release"
if (Test-Path $release) {
    Remove-Item $release -Recurse -Force
}

$env:CSC_IDENTITY_AUTO_DISCOVERY = "false"
if ($env:MORPHD_SIGN_CERT) {
    # electron-builder reads CSC_LINK/CSC_KEY_PASSWORD and signs app + installers.
    $env:CSC_LINK = $env:MORPHD_SIGN_CERT
    if ($env:MORPHD_SIGN_PASSWORD) { $env:CSC_KEY_PASSWORD = $env:MORPHD_SIGN_PASSWORD }
    Write-Host "Authenticode signing enabled for Electron artifacts."
} else {
    Write-Warning "Electron artifacts will be unsigned (MORPHD_SIGN_CERT is not set)."
}
if ($ElectronMirror) { $env:ELECTRON_MIRROR = $ElectronMirror }
if ($BuilderMirror) { $env:ELECTRON_BUILDER_BINARIES_MIRROR = $BuilderMirror }

Push-Location (Join-Path $root "consumer\electron")
try {
    $targetArgs = @("--win", "--x64", "--publish", "never")
    if ($PortableOnly) { $targetArgs = @("--win", "portable", "--x64", "--publish", "never") }
    & npm.cmd run dist -- @targetArgs
    if ($LASTEXITCODE -ne 0) { throw "electron-builder failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}

# PRD v0.6 / FR-C15: harness2-morphd-portable.exe is REQUIRED; the NSIS
# installer (harness2-morphd-setup.exe) is optional and only reported when present.
$installers = @(Get-ChildItem $release -File -Filter "*.exe")
$portable = $installers | Where-Object { $_.Name -eq "harness2-morphd-portable.exe" }
if (-not $portable) {
    throw "The required portable artifact harness2-morphd-portable.exe was not produced in $release."
}
$nsis = $installers | Where-Object { $_.Name -eq "harness2-morphd-setup.exe" }
if ($nsis) {
    Write-Host "optional NSIS installer present: $($nsis.Name)"
} else {
    Write-Host "NSIS installer not built (optional per PRD v0.6)."
}
$installers | ForEach-Object {
    $size = [math]::Round($_.Length / 1MB, 1)
    Write-Host "installer: $($_.FullName) ($size MB)"
}

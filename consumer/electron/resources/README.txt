Place the one-file Windows engine at resources/engine/morphd-engine.exe before packaging.
scripts/build_electron.ps1 copies dist/morphd-engine.exe (produced by
scripts/build_engine.ps1 / PyInstaller) here and writes the adjacent SHA256SUMS; at runtime
engine.ts verifies that checksum before launching and never downloads an engine.

The current release is unsigned; Authenticode signing remains pending.

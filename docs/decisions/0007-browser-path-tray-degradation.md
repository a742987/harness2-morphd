# ADR-0007: Browser-path tray degradation is explicit, never faked

**Status:** accepted

## Context

PRD §4.5 requires a runtime tray on desktop paths and allows degradation when there is no
desktop environment ("无桌面环境降级为仅 Web UI 并明确提示"). The NPM/browser path depends on
the optional `pystray`/`Pillow` extras (and on a real interactive Windows session); headless
or session-0 contexts cannot render a notification-area icon. Silently skipping the tray
would leave users believing auto-trigger affordances exist when they don't; showing a fake
tray would violate the "no fabricated capability" rule (§4.6 note: 不支持的能力必须明示).

## Decision

When `pystray`/`Pillow` are unavailable or no desktop session exists, the tray helper degrades
to the browser UI and reports the degradation explicitly (message in the helper and the
Tray-related status surface). No placeholder tray, no polling "pseudo-tray", no daemon to
compensate. The Electron path and the adapted NPM tray helper provide the real menu; both
live and die with the host server.

## Consequences

- Degradation is visible and testable in headless environments while real tray GUI evidence
  stays an `n/a` register item (owner: release owner).
- "关闭窗口默认隐藏到托盘" only applies where a tray exists; elsewhere closing the UI window
  never implies background life (R2/FR-C3 unchanged).
- Documented in `docs/prd-mapping.md` (C.4.6/C17) and `docs/verification.md`.

# ADR-0013: OS shell/app icons are exempt from the UI radius tokens

**Status:** accepted

## Context

PRD §7.4 already exempts "OS 原生菜单/文件选择器/标题栏" from the design system, and states
user content / third-party logos as a content exception. FR-C18's lint enforces 4/6/8/10px
radii for *UI chrome*. Two practical surfaces remained ambiguous: the product's own
application icon set (`build/icon.ico`, tray icons, start-menu tiles) and the native folder
picker window — both are rendered by Windows outside our CSS, and both have physical shapes
(square ICO frames, OS-drawn dialogs) that cannot be given 8px radii.

## Decision

OS-facing shell artwork and OS-drawn surfaces are exempt from the UI radius/color tokens:
`icon.ico`, tray icons, shortcuts and the native folder-picker dialog are shell/app surfaces,
not in-app UI chrome. The three-color/radius lint applies to the Web UI and Electron-drawn
chrome only. The exemption follows §7.4's own OS-surface exception and does not authorize any
in-app component to break the tokens.

## Consequences

- `check-design.mjs` and the visual matrix keep zero violations for in-app UI while shipping
  standard square Windows icon assets; no grey/alpha or >10px radius is introduced inside the
  app to "match" the icon.
- The audit finding about icon radii is closed as documented intent, not a lint gap.
- Brand colors for shell icons continue to follow C.8 (green value only, no NVIDIA marks).

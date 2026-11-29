# ADR-0012: Dark-theme focus ring = theme foreground plus green

**Status:** accepted

## Context

PRD §7.4 mandates a double focus ring (black + green) and the three-color token rule
(`#76B900` / `#FFFFFF` / `#000000` only, no greys or transparency). In the dark theme the
background is black and the foreground is white; a literal "black ring" would be invisible on
black, and inventing a fourth token (e.g. white-with-alpha) would violate the design lint.
§7.3/§7.4 nonetheless require 焦点可见 and WCAG 2.1 AA in both themes.

## Decision

The dark theme renders the focus double ring as **theme foreground (white) + green accent** —
the same two-token pattern mirrored for the inverted palette. This is recorded as the binding
interpretation of "黑+绿双环": the invariant is "two contrasting rings using only tokens,
always visible on the current surface", not the literal hex of both rings in both themes.
The design lint and axe/keyboard visual evidence continue to enforce visibility.

## Consequences

- Focus indication never relies on color alone against a matching background and stays within
  the three-token system.
- `consumer/web` design checks keep passing without introducing grey/alpha exceptions.
- If light/dark semantics ever need more ring variants, they must extend this ADR rather
  than add tokens.

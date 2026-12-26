#!/usr/bin/env node
// Enforce the NVIDIA Green / Mono design contract (PRD-v0.6 §7.4 / FR-C18).
// Rejects: non-token hex colors, rgba/hsla/opacity, gradients, any radius outside
// {4,6,8,10}px (multi-value shorthand, corners, non-px units, 0, 50%), blurred/alpha
// box-shadows (per-shadow parsing, incl. unitless-zero offsets), named CSS colors used
// as UI colors, and camelCase JSX style props. Scope: src/**, index.html, public/*.svg.
import { readFileSync, readdirSync, statSync, existsSync } from "node:fs";
import { dirname, join, extname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = dirname(fileURLToPath(import.meta.url));
const webRoot = resolve(scriptDir, "..");
const srcRoot = join(webRoot, "src");
const allowedHex = new Set(["#76B900", "#FFFFFF", "#000000"]);
const allowedRadii = new Set(["4px", "6px", "8px", "10px"]);
const errors = [];

// Named CSS colors that would introduce a fourth/non-token UI color or transparency.
// `currentColor` and the layout keywords are intentionally excluded (they are not colors).
const namedColors = new Set([
  "red", "green", "blue", "gray", "grey", "black", "white", "orange", "purple", "yellow",
  "pink", "brown", "gold", "silver", "cyan", "magenta", "lime", "teal", "navy", "maroon",
  "olive", "aqua", "fuchsia", "indigo", "violet", "transparent", "crimson", "salmon", "khaki",
]);
const colorProperties =
  /(?:^|[\s;{])(color|background|background-color|border|border-color|border-\w+-color|outline|outline-color|fill|stroke|box-shadow|text-shadow)\s*:\s*([^;}]+)/gi;

function files(dir) {
  const out = [];
  if (!existsSync(dir)) return out;
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) out.push(...files(path));
    else if ([".css", ".tsx", ".ts", ".svg"].includes(extname(path))) out.push(path);
  }
  return out;
}

// Every value token of a radius property must be an allowed token (no 0, no %, no >10).
function checkRadius(rel, propRegex) {
  for (const match of [...readText(rel).matchAll(propRegex)]) {
    const value = match[1];
    for (const token of value.split(/\s+/).filter(Boolean)) {
      if (allowedRadii.has(token.toLowerCase())) continue;
      if (/^var\(--radius-(4|6|8|10)\)$/i.test(token)) continue;
      if (token.trim() === "") continue;
      errors.push(`${rel}: radius token "${token}" outside 4/6/8/10px (from "${value.trim()}")`);
    }
  }
}

const textCache = new Map();
function readText(rel) {
  if (!textCache.has(rel)) textCache.set(rel, fileContents.get(rel));
  return textCache.get(rel);
}

const fileContents = new Map();
const scanTargets = [...files(srcRoot)];
if (existsSync(join(webRoot, "index.html"))) scanTargets.push(join(webRoot, "index.html"));
for (const extra of listPublic()) scanTargets.push(extra);

function listPublic() {
  const dir = join(webRoot, "public");
  if (!existsSync(dir)) return [];
  return readdirSync(dir)
    .filter((name) => [".svg", ".html"].includes(extname(name)))
    .map((name) => join(dir, name));
}

for (const path of scanTargets) {
  const rel = path.startsWith(srcRoot)
    ? `src${path.slice(srcRoot.length).replace(/\\/g, "/")}`
    : path.replace(`${webRoot}${path.sep === "\\" ? "\\" : "/"}`, "").replace(/\\/g, "/");
  const text = readFileSync(path, "utf8");
  fileContents.set(rel, text);

  // --- Colors ---
  for (const match of text.matchAll(/#[0-9a-fA-F]{3,8}\b/g)) {
    if (!allowedHex.has(match[0].toUpperCase())) errors.push(`${rel}: forbidden color ${match[0]}`);
  }
  if (/rgba?\(/i.test(text)) errors.push(`${rel}: rgba() is forbidden`);
  if (/hsla?\(/i.test(text)) errors.push(`${rel}: hsla() is forbidden`);
  if (/gradient\(/i.test(text)) errors.push(`${rel}: gradients are forbidden`);
  if (/opacity\s*:/i.test(text)) errors.push(`${rel}: opacity is forbidden in UI colors`);
  // Transparency/tint vectors beyond rgba()/opacity: CSS filters, color-mix(), blend modes.
  if (/filter\s*:\s*[^;}]*?(opacity|blur|brightness|contrast)\(/i.test(text))
    errors.push(`${rel}: CSS filter-based transparency/blur is forbidden`);
  if (/color-mix\(/i.test(text)) errors.push(`${rel}: color-mix() is forbidden (transparency/off-token tint)`);
  if (/(?:mix|background)-blend-mode\s*:/i.test(text)) errors.push(`${rel}: blend modes are forbidden`);
  // Named CSS colors used as a UI value (not inside JS identifiers or comments with
  // punctuation) — matched only in value position of a color-ish property. var()
  // aliases resolve to design tokens at runtime, so strip them before word matching.
  for (const match of text.matchAll(colorProperties)) {
    const value = match[2].replace(/var\([^)]*\)/gi, " ");
    for (const word of value.matchAll(/[a-zA-Z]+/g)) {
      const name = word[0].toLowerCase();
      if (namedColors.has(name)) {
        errors.push(`${rel}: named CSS color "${word[0]}" is forbidden in ${match[1]}`);
      }
    }
  }

  // --- Border radius (kebab + camel, every token incl. corners/shorthand) ---
  checkRadius(rel, /border(?:-[a-z-]+)?-radius\s*:\s*([^;}"'\n]+)/gi);
  checkRadius(rel, /border(?:Top|Bottom|Inline|Block)(?:Left|Right|Start|End)?Radius\s*:\s*["'`]?([^;}"'`\n]+)/g);
  checkRadius(rel, /borderRadius\s*:\s*["'`]?([^;}"'`\n]+)/g);

  // --- box-shadow: per-shadow parsing, blur token even with unitless zeros ---
  for (const match of text.matchAll(/(?:box-shadow|boxShadow)\s*:\s*["'`]?([^;}"'`\n]+)/gi)) {
    const value = match[1];
    // Split on commas that separate shadows; skip var() aliases we cannot resolve.
    for (const shadow of value.split(/,(?![^(]*\))/)) {
      const trimmed = shadow.trim();
      if (!trimmed || trimmed.includes("var(")) continue;
      const tokens = tokenizeShadow(trimmed);
      const lengths = tokens.filter((t) => t.length !== undefined);
      // Inset first, then offsets; blur is the 3rd length token.
      const blur = lengths[2];
      if (blur && blur.length !== 0) {
        errors.push(`${rel}: blurred box-shadow is forbidden (${trimmed})`);
      }
      // Any alpha/transparent inside the shadow.
      if (/rgb|hsla|opacity|transparent/i.test(trimmed)) {
        errors.push(`${rel}: alpha in box-shadow is forbidden (${trimmed})`);
      }
    }
  }
}

function tokenizeShadow(value) {
  return value.split(/\s+/).filter(Boolean).map((token) => {
    const m = /^(-?\d*\.?\d+)(px|rem|em|%)?$/.exec(token);
    if (!m) return { token, length: undefined };
    const num = parseFloat(m[1]);
    return { token, length: m[2] ? num : num, unit: m[2] || "px" };
  });
}

// JSX style={{ ... }} object literal scanning for camelCase forbidden props.
for (const [rel, text] of fileContents) {
  if (!rel.endsWith(".tsx") && !rel.endsWith(".jsx")) continue;
  for (const match of text.matchAll(/style=\{\{([^}]*)\}\}/gs)) {
    const body = match[1];
    if (/\bopacity\b/i.test(body)) errors.push(`${rel}: opacity in inline style is forbidden`);
    if (/\bboxShadow\b/i.test(body)) errors.push(`${rel}: boxShadow in inline style needs review (blurs/alpha forbidden)`);
    if (/rgba?\(|hsla?\(|gradient\(/i.test(body)) errors.push(`${rel}: alpha/gradient in inline style is forbidden`);
  }
}

if (errors.length) {
  console.error("design check failed:\n" + [...new Set(errors)].map((e) => " - " + e).join("\n"));
  process.exit(1);
}
console.log("design check passed");

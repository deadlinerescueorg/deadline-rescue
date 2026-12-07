/**
 * WCAG contrast checks for every palette in both light and dark mode.
 *
 * Reads the design tokens straight from `style.css`: the `:root` block holds
 * the shared colour tokens, each declared as `light-dark(#light, #dark)`, and
 * each `[data-palette="…"]` block (Green is also `:root`'s) sets the accent
 * and surface tokens. For
 * every palette × mode the key text pairs must reach AA (4.5:1) and
 * component edges 3:1, and the action colour must stay clearly apart from
 * the alert colour so a palette never reads as a warning.
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { PALETTES } from "./theme.js";

const CSS = readFileSync(
  fileURLToPath(new URL("./style.css", import.meta.url)),
  "utf8",
);

/**
 * Collect `--token: light-dark(#a, #b)` declarations from one CSS block.
 * @param {string} body The text between a rule's braces.
 * @returns {Record<string, [string, string]>} token → [light, dark] hex.
 */
function tokens(body) {
  const found = {};
  const pattern =
    /(--[\w-]+):\s*light-dark\(\s*(#[0-9a-f]{6})\s*,\s*(#[0-9a-f]{6})\s*\)/gi;
  for (const [, name, light, dark] of body.matchAll(pattern)) {
    found[name] = [light, dark];
  }
  return found;
}

/** The first rule body whose selector is exactly `selector`. */
function block(selector) {
  const start = CSS.indexOf(`${selector} {`);
  if (start < 0) throw new Error(`No "${selector}" rule in style.css`);
  const open = CSS.indexOf("{", start);
  return CSS.slice(open + 1, CSS.indexOf("}", open));
}

// Shared tokens, then the default (Green) palette, which `:root` also uses.
const BASE = {
  ...tokens(block(":root")),
  ...tokens(block('[data-palette="green"]')),
};

/** Resolved hex colours for one palette and mode (0 light, 1 dark). */
function resolve(palette, mode) {
  const own = tokens(block(`[data-palette="${palette}"]`));
  const merged = { ...BASE, ...own };
  return Object.fromEntries(
    Object.entries(merged).map(([name, pair]) => [name, pair[mode]]),
  );
}

function channel(value) {
  const c = value / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function rgb(hex) {
  return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
}

function luminance(hex) {
  const [r, g, b] = rgb(hex).map(channel);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG 2 contrast ratio between two hex colours. */
function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/** Hue angle in degrees (0–360) of a hex colour. */
function hue(hex) {
  const [r, g, b] = rgb(hex).map((v) => v / 255);
  const max = Math.max(r, g, b);
  const d = max - Math.min(r, g, b);
  if (d === 0) return 0;
  const h =
    max === r
      ? ((g - b) / d) % 6
      : max === g
        ? (b - r) / d + 2
        : (r - g) / d + 4;
  return (h * 60 + 360) % 360;
}

const TEXT = [
  ["--ink", "--fog"],
  ["--ink", "--paper"],
  ["--ink", "--lichen"],
  ["--ink-soft", "--paper"],
  ["--ink-soft", "--fog"],
  ["--pine", "--paper"],
  ["--pine", "--fog"],
  ["--pine", "--lichen"],
  ["--on-pine", "--pine"],
  ["--on-pine", "--pine-strong"],
  ["--hero-ink", "--hero-base"],
  ["--hero-ink", "--hero-glow"],
  ["--hero-muted", "--hero-base"],
  ["--hero-muted", "--hero-glow"],
  ["--alert", "--paper"],
  ["--alert", "--alert-soft"],
  ["--daybreak-ink", "--daybreak-soft"],
  ["--on-daybreak", "--daybreak"],
];
const EDGES = [
  ["--line-strong", "--paper"],
  ["--line-strong", "--fog"],
  ...[0, 1, 2, 3, 4, 5].map((i) => [`--c${i}-edge`, "--paper"]),
];

describe("theme tokens", () => {
  it("parses every token pair it checks from style.css", () => {
    for (const [a, b] of [...TEXT, ...EDGES]) {
      expect(BASE[a], a).toBeDefined();
      expect(BASE[b], b).toBeDefined();
    }
  });

  for (const { id } of PALETTES) {
    for (const [mode, name] of [
      [0, "light"],
      [1, "dark"],
    ]) {
      describe(`${id} ${name}`, () => {
        const colours = resolve(id, mode);

        it.each(TEXT)("%s on %s reaches 4.5:1", (fg, bg) => {
          expect(contrast(colours[fg], colours[bg])).toBeGreaterThanOrEqual(
            4.5,
          );
        });

        it.each(EDGES)("%s against %s reaches 3:1", (edge, bg) => {
          expect(contrast(colours[edge], colours[bg])).toBeGreaterThanOrEqual(
            3,
          );
        });

        it("keeps the action colour clearly apart from the alert colour", () => {
          const apart = Math.abs(
            hue(colours["--pine"]) - hue(colours["--alert"]),
          );
          expect(Math.min(apart, 360 - apart)).toBeGreaterThanOrEqual(30);
        });
      });
    }
  }
});

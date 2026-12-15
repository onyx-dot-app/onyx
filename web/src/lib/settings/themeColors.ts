import type { EnterpriseSettings } from "@/lib/settings/types";

export interface ThemeColors {
  primary: string | null;
  accent: string | null;
}

export interface ThemeColorsScope {
  light: string;
  dark: string;
}

// `html` raises the specificity over the token sheet's `:root` and `.dark`, so
// the override wins whatever order the stylesheets load in.
export const DOCUMENT_THEME_SCOPE: ThemeColorsScope = {
  light: "html:root",
  dark: "html.dark",
};

type Rgb = [number, number, number];

const WHITE: Rgb = [255, 255, 255];
const BLACK: Rgb = [0, 0, 0];
// WCAG AA for body text.
const MIN_TEXT_CONTRAST = 4.5;

const HEX_COLOR = /^#[0-9a-fA-F]{6}$/;

export function isHexColor(value: string): boolean {
  return HEX_COLOR.test(value);
}

export function themeColorsOf(
  settings: EnterpriseSettings | null | undefined
): ThemeColors {
  return {
    primary: settings?.theme_primary_color ?? null,
    accent: settings?.theme_accent_color ?? null,
  };
}

function parseHex(hex: string | null): Rgb | null {
  if (!hex || !isHexColor(hex)) return null;
  return [
    parseInt(hex.slice(1, 3), 16),
    parseInt(hex.slice(3, 5), 16),
    parseInt(hex.slice(5, 7), 16),
  ];
}

function toHex(rgb: Rgb): string {
  const hex = rgb.map((c) => Math.round(c).toString(16).padStart(2, "0"));
  return `#${hex.join("")}`;
}

function mix(color: Rgb, toward: Rgb, amount: number): Rgb {
  const channel = (c: number, t: number) => c + (t - c) * amount;
  return [
    channel(color[0], toward[0]),
    channel(color[1], toward[1]),
    channel(color[2], toward[2]),
  ];
}

function linear(channel: number): number {
  const s = channel / 255;
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}

function luminance([r, g, b]: Rgb): number {
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

function contrastRatio(a: Rgb, b: Rgb): number {
  const la = luminance(a);
  const lb = luminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

// Moves `color` toward `toward` until it reads as text on `background`.
function readableOn(color: Rgb, background: Rgb, toward: Rgb): Rgb {
  for (let step = 0; step <= 20; step++) {
    const candidate = mix(color, toward, step * 0.05);
    if (contrastRatio(candidate, background) >= MIN_TEXT_CONTRAST) {
      return candidate;
    }
  }
  return toward;
}

function primaryVars(primary: Rgb) {
  const foreground =
    contrastRatio(primary, WHITE) >= contrastRatio(primary, BLACK)
      ? WHITE
      : BLACK;
  return {
    "--theme-primary-04": toHex(mix(primary, WHITE, 0.15)),
    "--theme-primary-05": toHex(primary),
    "--theme-primary-06": toHex(mix(primary, BLACK, 0.15)),
    "--theme-primary-foreground": toHex(foreground),
  };
}

// The selection scale runs from a faint tint of the page background (00) to
// the text step (05) and its pressed state (06), so it flips per mode.
function accentVars(accent: Rgb, background: Rgb, ink: Rgb) {
  const text = readableOn(accent, background, ink);
  return {
    "--action-selection-00": toHex(mix(accent, background, 0.96)),
    "--action-selection-01": toHex(mix(accent, background, 0.92)),
    "--action-selection-02": toHex(mix(accent, background, 0.85)),
    "--action-selection-03": toHex(mix(accent, background, 0.65)),
    "--action-selection-04": toHex(mix(text, background, 0.2)),
    "--action-selection-05": toHex(text),
    "--action-selection-06": toHex(mix(text, ink, 0.15)),
    "--action-text-link-05": toHex(text),
  };
}

function block(selector: string, vars: Record<string, string>): string {
  const body = Object.entries(vars)
    .map(([name, value]) => `${name}:${value};`)
    .join("");
  return `${selector}{${body}}`;
}

/** CSS that overrides the brand tokens, or `null` when no color is set. */
export function themeColorsCss(
  colors: ThemeColors,
  scope: ThemeColorsScope
): string | null {
  const primary = parseHex(colors.primary);
  const accent = parseHex(colors.accent);
  const blocks: string[] = [];
  if (primary) {
    blocks.push(block(`${scope.light},${scope.dark}`, primaryVars(primary)));
  }
  if (accent) {
    // The light selector also matches in dark mode at the same specificity,
    // so the dark block must come after it.
    blocks.push(block(scope.light, accentVars(accent, WHITE, BLACK)));
    blocks.push(block(scope.dark, accentVars(accent, BLACK, WHITE)));
  }
  return blocks.length ? blocks.join("") : null;
}

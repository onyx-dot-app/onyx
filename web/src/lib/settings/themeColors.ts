import { varsLight } from "@onyx-ai/shared/native";
import type { EnterpriseSettings } from "@/lib/settings/types";

export interface ThemeColors {
  background: string | null;
  text: string | null;
  primary: string | null;
  accent: string | null;
}

// `html` raises the specificity over the token sheet's `:root` and `.dark`, so
// the override wins whatever order the stylesheets load in.
const LIGHT_SCOPE = "html:root";
const DARK_SCOPE = "html.dark";

type Rgb = [number, number, number];

const WHITE: Rgb = [255, 255, 255];
const BLACK: Rgb = [0, 0, 0];
// WCAG AA for body text.
const MIN_TEXT_CONTRAST = 4.5;
// The muted text steps are the text color at 20-60% opacity, so the base pair
// needs far more than AA for them to stay legible.
export const MIN_NEUTRAL_CONTRAST = 10;

const HEX_COLOR = /^#[0-9a-fA-F]{6}$/;

// Every background, border and text token resolves through these primitives,
// so rebuilding them from the two neutral colors recolors the whole app.
const NEUTRAL_SCALE = /^--(grey|tint|onyx-ink|onyx-chrome)-\d+$/;
const ALPHA_SCALE = /^--alpha-grey-(100|00)-\d+$/;

export function isHexColor(value: string): boolean {
  return HEX_COLOR.test(value);
}

export function themeColorsOf(
  settings: EnterpriseSettings | null | undefined
): ThemeColors {
  return {
    background: settings?.theme_background_color ?? null,
    text: settings?.theme_text_color ?? null,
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

/** Why a background and text pair cannot be used, or `null` when it can. */
export function neutralColorsIssue(
  background: string,
  text: string
): "order" | "contrast" | null {
  const paper = parseHex(background || "#ffffff");
  const ink = parseHex(text || "#000000");
  if (!paper || !ink) return null;
  if (luminance(paper) <= luminance(ink)) return "order";
  if (contrastRatio(paper, ink) < MIN_NEUTRAL_CONTRAST) return "contrast";
  return null;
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

// Each stock step keeps its place between white and black, now between the
// background and the text color. Light mode reads the scale from one end and
// dark mode from the other, so the same pair themes both.
function neutralVars(paper: Rgb, ink: Rgb): Record<string, string> {
  const vars: Record<string, string> = {};
  for (const [name, value] of Object.entries(varsLight)) {
    const stock = parseHex(value.slice(0, 7));
    if (!stock) continue;
    if (NEUTRAL_SCALE.test(name)) {
      const darkness = 1 - (stock[0] + stock[1] + stock[2]) / (3 * 255);
      vars[name] = toHex(mix(paper, ink, darkness));
    } else if (ALPHA_SCALE.test(name)) {
      const base = name.startsWith("--alpha-grey-100-") ? ink : paper;
      vars[name] = `${toHex(base)}${value.slice(7)}`;
    }
  }
  return vars;
}

function primaryVars(primary: Rgb, paper: Rgb, ink: Rgb) {
  const foreground =
    contrastRatio(primary, paper) >= contrastRatio(primary, ink) ? paper : ink;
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

/** CSS that overrides the theme tokens, or `null` when no color is set. */
export function themeColorsCss(colors: ThemeColors): string | null {
  const background = parseHex(colors.background);
  const text = parseHex(colors.text);
  const primary = parseHex(colors.primary);
  const accent = parseHex(colors.accent);
  const paper = background ?? WHITE;
  const ink = text ?? BLACK;
  const both = `${LIGHT_SCOPE},${DARK_SCOPE}`;

  const blocks: string[] = [];
  if (background || text) {
    blocks.push(block(both, neutralVars(paper, ink)));
  }
  if (primary) {
    blocks.push(block(both, primaryVars(primary, paper, ink)));
  }
  if (accent) {
    // The light selector also matches in dark mode at the same specificity,
    // so the dark block must come after it.
    blocks.push(block(LIGHT_SCOPE, accentVars(accent, paper, ink)));
    blocks.push(block(DARK_SCOPE, accentVars(accent, ink, paper)));
  }
  return blocks.length ? blocks.join("") : null;
}

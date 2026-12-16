import { varsLight } from "@onyx-ai/shared/native";
import type { EnterpriseSettings } from "@/lib/settings/types";

export interface ThemeColors {
  base: string | null;
  accent: string | null;
  contrast: number | null;
}

export const MIN_CONTRAST = 0;
export const MAX_CONTRAST = 100;
// Stock Onyx is black text on white, the highest contrast.
export const DEFAULT_CONTRAST = MAX_CONTRAST;

// `html` raises the specificity over the token sheet's `:root` and `.dark`, so
// the override wins whatever order the stylesheets load in.
const LIGHT_SCOPE = "html:root";
const DARK_SCOPE = "html.dark";

type Rgb = [number, number, number];
type Lab = [number, number, number];

const WHITE: Rgb = [255, 255, 255];
const BLACK: Rgb = [0, 0, 0];
// WCAG AA for body text.
const MIN_TEXT_CONTRAST = 4.5;
// WCAG AA for graphics such as the logo.
const MIN_GRAPHIC_CONTRAST = 3;
// The muted text steps are the text color at 20-60% opacity, so the lowest
// contrast setting still needs far more than AA for them to stay legible.
const LOWEST_NEUTRAL_CONTRAST = 10;
// Page lightness (OKLab L) per mode. Inside these ends every page can reach
// LOWEST_NEUTRAL_CONTRAST.
const LIGHT_PAGE_MIN_L = 0.9;
const DARK_PAGE_MAX_L = 0.3;
// Text takes the base hue as a faint tint, never as a color.
const TEXT_MAX_CHROMA = 0.03;

const HEX_COLOR = /^#[0-9a-fA-F]{6}$/;

// Every background, border and text token resolves through these primitives,
// so rebuilding them from a page and a text color recolors the whole app.
const NEUTRAL_SCALE = /^--(grey|tint|onyx-ink|onyx-chrome)-\d+$/;
const ALPHA_SCALE = /^--alpha-grey-(100|00)-\d+$/;

export function isHexColor(value: string): boolean {
  return HEX_COLOR.test(value);
}

export function themeColorsOf(
  settings: EnterpriseSettings | null | undefined
): ThemeColors {
  return {
    base: settings?.theme_base_color ?? null,
    accent: settings?.theme_accent_color ?? null,
    contrast: settings?.theme_contrast ?? null,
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
  return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}

function encode(value: number): number {
  const v = Math.min(1, Math.max(0, value));
  const s = v <= 0.0031308 ? v * 12.92 : 1.055 * v ** (1 / 2.4) - 0.055;
  return s * 255;
}

function luminance([r, g, b]: Rgb): number {
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

function contrastRatio(a: Rgb, b: Rgb): number {
  const la = luminance(a);
  const lb = luminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

// OKLab keeps equal lightness looking equally light across hues, so any base
// color gives an even scale.
function toOklab([r, g, b]: Rgb): Lab {
  const [lr, lg, lb] = [linear(r), linear(g), linear(b)];
  const l = Math.cbrt(
    0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb
  );
  const m = Math.cbrt(
    0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb
  );
  const s = Math.cbrt(
    0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb
  );
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}

// Linear sRGB, which falls outside 0-1 when the color is out of gamut.
function oklabToLinear([L, a, b]: Lab): Rgb {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ];
}

function inGamut(rgb: Rgb): boolean {
  return rgb.every((c) => c >= -1e-4 && c <= 1 + 1e-4);
}

// The color at lightness `L` with the hue of `lab` and its chroma scaled by
// `chroma`, with chroma lowered until the color fits sRGB.
function atLightness(lab: Lab, L: number, chroma = 1): Rgb {
  const scaled = (k: number): Lab => [
    L,
    lab[1] * chroma * k,
    lab[2] * chroma * k,
  ];
  let fit = 1;
  if (!inGamut(oklabToLinear(scaled(fit)))) {
    let low = 0;
    let high = 1;
    for (let i = 0; i < 20; i++) {
      const mid = (low + high) / 2;
      if (inGamut(oklabToLinear(scaled(mid)))) low = mid;
      else high = mid;
    }
    fit = low;
  }
  const [r, g, b] = oklabToLinear(scaled(fit));
  return [encode(r), encode(g), encode(b)];
}

// Light mode shows a light base as picked and dark mode shows a dark base as
// picked. The other mode keeps the hue at the mirrored lightness.
function pagesFor(base: Rgb): { light: Rgb; dark: Rgb } {
  const lab = toOklab(base);
  const L = lab[0];
  const lightL =
    L >= 0.6
      ? Math.max(L, LIGHT_PAGE_MIN_L)
      : 1 - Math.min(L, DARK_PAGE_MAX_L) / 3;
  const darkL = (1 - lightL) * 3;
  return {
    light: lightL === L ? base : atLightness(lab, lightL),
    dark: darkL === L ? base : atLightness(lab, darkL),
  };
}

// The text color nearest the page that reaches the contrast setting. 0 gives
// LOWEST_NEUTRAL_CONTRAST and 100 gives the most the page allows.
function textOn(page: Rgb, dark: boolean, contrast: number): Rgb {
  const lab = toOklab(page);
  const chroma = Math.hypot(lab[1], lab[2]);
  const tint = chroma > 0 ? Math.min(1, TEXT_MAX_CHROMA / chroma) : 0;
  const end = dark ? 1 : 0;
  const best = contrastRatio(page, atLightness(lab, end, tint));
  const share =
    Math.min(MAX_CONTRAST, Math.max(MIN_CONTRAST, contrast)) / MAX_CONTRAST;
  const target =
    LOWEST_NEUTRAL_CONTRAST + (best - LOWEST_NEUTRAL_CONTRAST) * share;
  let near = lab[0];
  let far = end;
  for (let i = 0; i < 24; i++) {
    const mid = (near + far) / 2;
    if (contrastRatio(page, atLightness(lab, mid, tint)) >= target) far = mid;
    else near = mid;
  }
  return atLightness(lab, far, tint);
}

// Moves `color` toward `toward` until it stands out on `background`.
function readableOn(
  color: Rgb,
  background: Rgb,
  toward: Rgb,
  minContrast = MIN_TEXT_CONTRAST
): Rgb {
  for (let step = 0; step <= 20; step++) {
    const candidate = mix(color, toward, step * 0.05);
    if (contrastRatio(candidate, background) >= minContrast) {
      return candidate;
    }
  }
  return toward;
}

// Where a stock neutral sits between white (0) and black (1).
function darknessOf(hex: string): number {
  const stock = parseHex(hex.slice(0, 7)) ?? BLACK;
  return 1 - (stock[0] + stock[1] + stock[2]) / (3 * 255);
}

// Each stock step keeps its place between white and black, now between
// `paper` and `ink`. Light tokens read the page from the paper end and dark
// tokens from the ink end.
function neutralVars(paper: Rgb, ink: Rgb) {
  const vars = new Map<string, string>();
  for (const [name, value] of Object.entries(varsLight)) {
    if (NEUTRAL_SCALE.test(name)) {
      vars.set(name, toHex(mix(paper, ink, darknessOf(value))));
    } else if (ALPHA_SCALE.test(name)) {
      const end = name.startsWith("--alpha-grey-100-") ? ink : paper;
      vars.set(name, `${toHex(end)}${value.slice(7)}`);
    }
  }
  return Object.fromEntries(vars);
}

// The logo is primary on the page, so primary shifts per mode until it stands
// out (cardinal turns a lighter red on a dark page). The selection scale runs
// from a faint tint of the page (00) to the readable text step (05).
function accentVars(accent: Rgb, page: Rgb, text: Rgb) {
  const primary = readableOn(accent, page, text, MIN_GRAPHIC_CONTRAST);
  const foreground =
    contrastRatio(primary, page) >= contrastRatio(primary, text) ? page : text;
  const link = readableOn(accent, page, text);
  return {
    "--theme-primary-04": toHex(mix(primary, WHITE, 0.15)),
    "--theme-primary-05": toHex(primary),
    "--theme-primary-06": toHex(mix(primary, BLACK, 0.15)),
    "--theme-primary-foreground": toHex(foreground),
    "--action-selection-00": toHex(mix(accent, page, 0.96)),
    "--action-selection-01": toHex(mix(accent, page, 0.92)),
    "--action-selection-02": toHex(mix(accent, page, 0.85)),
    "--action-selection-03": toHex(mix(accent, page, 0.65)),
    "--action-selection-04": toHex(mix(link, page, 0.2)),
    "--action-selection-05": toHex(link),
    "--action-selection-06": toHex(mix(link, text, 0.15)),
    "--action-text-link-05": toHex(link),
  };
}

function block(selector: string, vars: Record<string, string>): string {
  const body = Object.entries(vars)
    .map(([name, value]) => `${name}:${value};`)
    .join("");
  return `${selector}{${body}}`;
}

/** CSS that overrides the theme tokens, or `null` when nothing is set. */
export function themeColorsCss(colors: ThemeColors): string | null {
  const base = parseHex(colors.base);
  const accent = parseHex(colors.accent);
  const { contrast } = colors;
  if (!base && !accent && contrast === null) return null;
  const pages = base ? pagesFor(base) : { light: WHITE, dark: BLACK };
  const rebuildNeutrals = base !== null || contrast !== null;

  const modeVars = (dark: boolean) => {
    const page = dark ? pages.dark : pages.light;
    const stockText = dark ? WHITE : BLACK;
    const text = rebuildNeutrals
      ? textOn(page, dark, contrast ?? DEFAULT_CONTRAST)
      : stockText;
    const parts = [];
    if (rebuildNeutrals) {
      parts.push(dark ? neutralVars(text, page) : neutralVars(page, text));
    }
    if (accent) parts.push(accentVars(accent, page, text));
    return Object.fromEntries(parts.flatMap((part) => Object.entries(part)));
  };

  // Both selectors match <html> in dark mode at the same specificity, so the
  // dark block must follow the light block.
  return (
    block(LIGHT_SCOPE, modeVars(false)) + block(DARK_SCOPE, modeVars(true))
  );
}

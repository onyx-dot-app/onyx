import {
  semanticRefsDark,
  semanticRefsLight,
  varsDark,
  varsLight,
} from "@onyx-ai/shared/native";
import type { EnterpriseSettings } from "@/lib/settings/types";

export interface ThemeColors {
  background: string | null;
  text: string | null;
  primary: string | null;
  accent: string | null;
  sidebar: string | null;
}

// `html` raises the specificity over the token sheet's `:root` and `.dark`, so
// the override wins whatever order the stylesheets load in.
const LIGHT_SCOPE = "html:root";
const DARK_SCOPE = "html.dark";

type Rgb = [number, number, number];
// Custom property name to value, written into one CSS rule.
type CssVars = Record<string, string>;

const WHITE: Rgb = [255, 255, 255];
const BLACK: Rgb = [0, 0, 0];
// WCAG AA for body text.
const MIN_TEXT_CONTRAST = 4.5;
// WCAG AA for graphics such as the logo.
const MIN_GRAPHIC_CONTRAST = 3;
// The muted text steps are the text color at 20-60% opacity, so the base pair
// needs far more than AA for them to stay legible.
export const MIN_NEUTRAL_CONTRAST = 10;

// The sidebar paints with this token, and these Opal elements hold the sidebar.
const SIDEBAR_SURFACE = "--background-tint-02";
const SIDEBAR_SELECTORS = [
  ".opal-sidebar-root__column",
  ".opal-sidebar-root__overlay",
];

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
    sidebar: settings?.theme_sidebar_color ?? null,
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

// Each stock step keeps its place between white and black, now between the
// background and the text color. Light mode reads the scale from one end and
// dark mode from the other, so the same pair themes both.
function neutralVars(paper: Rgb, ink: Rgb) {
  const vars = new Map<string, string>();
  for (const [name, value] of Object.entries(varsLight)) {
    if (NEUTRAL_SCALE.test(name)) {
      vars.set(name, toHex(mix(paper, ink, darknessOf(value))));
    } else if (ALPHA_SCALE.test(name)) {
      const base = name.startsWith("--alpha-grey-100-") ? ink : paper;
      vars.set(name, `${toHex(base)}${value.slice(7)}`);
    }
  }
  return Object.fromEntries(vars);
}

// Where a stock neutral sits between white (0) and black (1).
function darknessOf(hex: string | undefined): number {
  const stock = parseHex((hex ?? "#000000").slice(0, 7)) ?? BLACK;
  return 1 - (stock[0] + stock[1] + stock[2]) / (3 * 255);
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

function toHsl([r, g, b]: Rgb): Rgb {
  const [rn, gn, bn] = [r / 255, g / 255, b / 255];
  const max = Math.max(rn, gn, bn);
  const min = Math.min(rn, gn, bn);
  const l = (max + min) / 2;
  if (max === min) return [0, 0, l];
  const d = max - min;
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
  const h =
    max === rn
      ? ((gn - bn) / d + (gn < bn ? 6 : 0)) / 6
      : max === gn
        ? ((bn - rn) / d + 2) / 6
        : ((rn - gn) / d + 4) / 6;
  return [h, s, l];
}

function fromHsl([h, s, l]: Rgb): Rgb {
  if (s === 0) return [l * 255, l * 255, l * 255];
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
  const p = 2 * l - q;
  const hue = (t: number) => {
    const u = t < 0 ? t + 1 : t > 1 ? t - 1 : t;
    if (u < 1 / 6) return p + (q - p) * 6 * u;
    if (u < 1 / 2) return q;
    if (u < 2 / 3) return p + (q - p) * (2 / 3 - u) * 6;
    return p;
  };
  return [hue(h + 1 / 3) * 255, hue(h) * 255, hue(h - 1 / 3) * 255];
}

function isLightOn(color: Rgb, paper: Rgb, ink: Rgb): boolean {
  return contrastRatio(color, ink) >= contrastRatio(color, paper);
}

// A light sidebar would glare beside a dark page, so dark mode inverts its
// lightness and keeps its hue. A dark or saturated brand color stays as is.
function sidebarForMode(sidebar: Rgb, paper: Rgb, ink: Rgb, dark: boolean) {
  if (!dark || !isLightOn(sidebar, paper, ink)) return sidebar;
  const [h, s, l] = toHsl(sidebar);
  return fromHsl([h, s, 1 - l]);
}

// The sidebar is themed as its own island: its neutral tokens are rebuilt
// around its color, from the light or dark token mapping, whichever has text
// that reads on it.
function sidebarVars(sidebar: Rgb, paper: Rgb, ink: Rgb, primary: Rgb | null) {
  const lightIsland = isLightOn(sidebar, paper, ink);
  const refs = lightIsland ? semanticRefsLight : semanticRefsDark;
  const stock = lightIsland ? varsLight : varsDark;
  const d = darknessOf(stock[SIDEBAR_SURFACE]);
  // Solve for the scale end that puts the sidebar surface exactly on its color.
  const solve = (fixed: Rgb, t: number): Rgb => {
    const channel = (c: number, f: number) =>
      Math.min(255, Math.max(0, (c - f * (1 - t)) / t));
    return [
      channel(sidebar[0], fixed[0]),
      channel(sidebar[1], fixed[1]),
      channel(sidebar[2], fixed[2]),
    ];
  };
  const islandPaper = lightIsland ? solve(ink, 1 - d) : paper;
  const islandInk = lightIsland ? ink : solve(paper, d);
  const primitives = neutralVars(islandPaper, islandInk);

  const vars = new Map<string, string>();
  for (const [name, value] of Object.entries(refs)) {
    const ref = /^var\((--[a-z0-9-]+)\)$/.exec(value)?.[1];
    const resolved = ref ? primitives[ref] : undefined;
    if (resolved) vars.set(name, resolved);
  }
  vars.set(SIDEBAR_SURFACE, toHex(sidebar));
  if (!primary) return Object.fromEntries(vars);

  for (const name of vars.keys()) {
    if (name.startsWith("--theme-primary")) vars.delete(name);
  }
  if (contrastRatio(primary, sidebar) < MIN_GRAPHIC_CONTRAST) {
    // The brand color would vanish on the sidebar (a cardinal logo on a
    // cardinal sidebar), so primary fills there use the sidebar's text color.
    const fg = lightIsland ? islandInk : islandPaper;
    for (const [name, value] of Object.entries(primaryVars(fg, sidebar, fg))) {
      vars.set(name, value);
    }
  }
  return Object.fromEntries(vars);
}

function block(selector: string, vars: CssVars): string {
  const body = Object.entries(vars)
    .map(([name, value]) => `${name}:${value};`)
    .join("");
  return `${selector}{${body}}`;
}

function sidebarSelector(scope: string): string {
  return SIDEBAR_SELECTORS.map((s) => `${scope} ${s}`).join(",");
}

/** CSS that overrides the theme tokens, or `null` when no color is set. */
export function themeColorsCss(colors: ThemeColors): string | null {
  const background = parseHex(colors.background);
  const text = parseHex(colors.text);
  const primary = parseHex(colors.primary);
  const accent = parseHex(colors.accent);
  const sidebar = parseHex(colors.sidebar);
  if (!background && !text && !primary && !accent && !sidebar) return null;
  const paper = background ?? WHITE;
  const ink = text ?? BLACK;

  const modeVars = (dark: boolean) => {
    const parts = [];
    if (background || text) parts.push(neutralVars(paper, ink));
    const page = dark ? ink : paper;
    const pageInk = dark ? paper : ink;
    if (primary) {
      // The logo is primary on the page, so primary shifts per mode until it
      // stands out (cardinal turns a lighter red on a dark page).
      const shown = readableOn(primary, page, pageInk, MIN_GRAPHIC_CONTRAST);
      parts.push(primaryVars(shown, paper, ink));
    }
    if (accent) parts.push(accentVars(accent, page, pageInk));
    return Object.fromEntries(parts.flatMap((part) => Object.entries(part)));
  };

  // Both page selectors match <html> in dark mode at the same specificity, so
  // each dark block must follow its light block.
  const blocks = [
    block(LIGHT_SCOPE, modeVars(false)),
    block(DARK_SCOPE, modeVars(true)),
  ];
  if (sidebar) {
    for (const [scope, dark] of [
      [LIGHT_SCOPE, false],
      [DARK_SCOPE, true],
    ] as const) {
      const color = sidebarForMode(sidebar, paper, ink, dark);
      blocks.push(
        block(sidebarSelector(scope), sidebarVars(color, paper, ink, primary))
      );
    }
  }
  return blocks.join("");
}

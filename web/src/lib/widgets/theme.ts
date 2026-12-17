import {
  ANSWER_CATEGORY_TOKENS,
  ANSWER_ROLE_TOKENS,
  paletteTokenName,
  type PaletteMode,
  type PaletteToken,
} from "@/lib/appearance/answerPalette";
import { readThemeTokens } from "@/lib/appearance/themeTokens";

export type WidgetThemeMode = PaletteMode;

/** The theme a visual draws with: the mode and its CSS variables. */
export interface WidgetTheme {
  mode: WidgetThemeMode;
  variables: WidgetVariables;
  /** The OS or the app asks for reduced motion. */
  reducedMotion: boolean;
}

const [
  SERIES_1,
  SERIES_2,
  SERIES_3,
  SERIES_4,
  SERIES_5,
  SERIES_6,
  SERIES_7,
  SERIES_8,
] = ANSWER_CATEGORY_TOKENS;

/**
 * The CSS variables a visual can use, each with the Onyx design token it
 * takes its value from. The model's guidance teaches these names, so they
 * stay stable when Onyx renames its tokens or its answer palette changes.
 */
export const WIDGET_VARIABLE_TOKENS = {
  "--color-text": ANSWER_ROLE_TOKENS.text,
  "--color-text-muted": ANSWER_ROLE_TOKENS.mutedText,
  "--color-background": ANSWER_ROLE_TOKENS.page,
  "--color-surface": ANSWER_ROLE_TOKENS.surface,
  "--color-border": ANSWER_ROLE_TOKENS.divider,
  "--color-accent": ANSWER_ROLE_TOKENS.accent,
  "--color-on-accent": ANSWER_ROLE_TOKENS.onAccent,
  "--color-positive": ANSWER_ROLE_TOKENS.positive,
  "--color-negative": ANSWER_ROLE_TOKENS.negative,
  "--color-warning": ANSWER_ROLE_TOKENS.warning,
  "--color-series-1": SERIES_1,
  "--color-series-2": SERIES_2,
  "--color-series-3": SERIES_3,
  "--color-series-4": SERIES_4,
  "--color-series-5": SERIES_5,
  "--color-series-6": SERIES_6,
  "--color-series-7": SERIES_7,
  "--color-series-8": SERIES_8,
  // De-emphasized marks, beside an accent or a series colour.
  "--color-series-muted": ANSWER_ROLE_TOKENS.border,
  "--font-sans": "font-interface",
  "--font-mono": "font-dm-mono",
  "--radius": "radius-12",
} as const satisfies Record<string, PaletteToken>;

/**
 * Variables that the guidance does not teach, which the frame's aliases for
 * compatibility with Claude models read: the serif response font.
 */
export const WIDGET_COMPAT_TOKENS = {
  "--font-voice": "font-ibm-plex-serif",
} as const satisfies Record<string, PaletteToken>;

const WIDGET_TOKENS = { ...WIDGET_VARIABLE_TOKENS, ...WIDGET_COMPAT_TOKENS };

/** Widget variable name, such as `--color-text`, to its value. */
export type WidgetVariables = Partial<
  Record<keyof typeof WIDGET_TOKENS, string>
>;

// A value goes into the visual's style sheet: one that could end its rule or
// the style element is left out.
const UNSAFE_CSS_VALUE = /[<>{};\\]/;

/**
 * The widget variables in `mode`, from `token`, which gives an Onyx token's
 * value by name (`readThemeTokens`). Empty and unsafe values are left out.
 */
export function widgetThemeVariables(
  token: (name: string) => string,
  mode: WidgetThemeMode
): WidgetVariables {
  const variables: WidgetVariables = {};
  // SAFETY: the keys of a constant object literal.
  for (const name of Object.keys(WIDGET_TOKENS) as Array<
    keyof typeof WIDGET_TOKENS
  >) {
    const value = token(paletteTokenName(WIDGET_TOKENS[name], mode));
    if (value && !UNSAFE_CSS_VALUE.test(value)) variables[name] = value;
  }
  return variables;
}

// The last fonts read and their rules. The rules change only when the user
// picks another font, and reading them walks every rule of every sheet.
let fontFaceCache: { fonts: string; rules: string } | null = null;

/**
 * The page's `@font-face` rules for the families of the interface and mono
 * fonts, with absolute URLs, so a visual draws text in the user's fonts. The
 * document's origin serves the font files.
 */
export function readWidgetFontFaces(): string {
  const token = readThemeTokens();
  const fonts = `${token("font-interface")}|${token("font-dm-mono")}|${token("font-ibm-plex-serif")}`;
  if (fontFaceCache?.fonts === fonts) return fontFaceCache.rules;
  const families = new Set(
    fonts
      .split(/[|,]/)
      .map((family) => family.trim().replace(/^["']|["']$/g, ""))
  );
  const rules: string[] = [];
  for (const sheet of Array.from(document.styleSheets)) {
    let sheetRules: CSSRuleList;
    try {
      sheetRules = sheet.cssRules;
    } catch {
      // Another origin's style sheet cannot be read.
      continue;
    }
    for (const rule of Array.from(sheetRules)) {
      if (rule.type !== CSSRule.FONT_FACE_RULE) continue;
      // SAFETY: a rule of the font face type is a CSSFontFaceRule.
      const family = (rule as CSSFontFaceRule).style
        .getPropertyValue("font-family")
        .trim()
        .replace(/^["']|["']$/g, "");
      if (!families.has(family)) continue;
      const base = sheet.href ?? document.baseURI;
      rules.push(
        rule.cssText.replace(
          /url\((["']?)([^"')]+)\1\)/g,
          (_, _quote: string, url: string) =>
            `url("${new URL(url, base).href}")`
        )
      );
    }
  }
  // Style sheets that have not loaded yet give no rules: read them again.
  if (rules.length > 0) fontFaceCache = { fonts, rules: rules.join("") };
  return rules.join("");
}

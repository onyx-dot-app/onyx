import { readThemeTokens } from "@/lib/appearance/themeTokens";

export type WidgetThemeMode = "light" | "dark";

/** The theme a visual draws with: the mode and its CSS variables. */
export interface WidgetTheme {
  mode: WidgetThemeMode;
  variables: WidgetVariables;
}

/**
 * The CSS variables a visual can use, each with the Onyx design token it
 * takes its value from (one token, or one per mode). The model's guidance
 * teaches these names, so they stay stable when Onyx renames its tokens.
 * The background and surface follow the code panel that holds the visual.
 */
export const WIDGET_VARIABLE_TOKENS = {
  "--color-text": "text-05",
  "--color-text-muted": "text-03",
  "--color-background": {
    light: "background-tint-00",
    dark: "background-neutral-01",
  },
  "--color-surface": {
    light: "background-tint-02",
    dark: "background-neutral-02",
  },
  "--color-border": "border-02",
  "--color-accent": "theme-blue-05",
  "--color-positive": "status-success-05",
  "--color-negative": "status-error-05",
  "--color-warning": "status-warning-05",
  "--color-series-1": "theme-blue-05",
  "--color-series-2": "theme-purple-05",
  "--color-series-3": "theme-green-05",
  "--color-series-4": "theme-amber-05",
  "--color-series-5": "theme-orange-05",
  "--color-series-6": "theme-red-05",
  "--color-series-7": "theme-cyan-05",
  "--color-series-8": "theme-lime-05",
  "--font-sans": "font-interface",
  "--font-mono": "font-dm-mono",
  "--radius": "radius-08",
} as const satisfies Record<
  string,
  string | Readonly<Record<WidgetThemeMode, string>>
>;

/** Widget variable name, such as `--color-text`, to its value. */
export type WidgetVariables = Partial<
  Record<keyof typeof WIDGET_VARIABLE_TOKENS, string>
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
  for (const name of Object.keys(WIDGET_VARIABLE_TOKENS) as Array<
    keyof typeof WIDGET_VARIABLE_TOKENS
  >) {
    const source: string | Readonly<Record<WidgetThemeMode, string>> =
      WIDGET_VARIABLE_TOKENS[name];
    const value = token(typeof source === "string" ? source : source[mode]);
    if (value && !UNSAFE_CSS_VALUE.test(value)) variables[name] = value;
  }
  return variables;
}

/**
 * The page's `@font-face` rules for the families of the interface and mono
 * fonts, with absolute URLs, so a visual draws text in the user's fonts. The
 * document's origin serves the font files.
 */
export function readWidgetFontFaces(): string {
  const token = readThemeTokens();
  const families = new Set(
    ["font-interface", "font-dm-mono"].flatMap((name) =>
      token(name)
        .split(",")
        .map((family) => family.trim().replace(/^["']|["']$/g, ""))
    )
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
  return rules.join("");
}

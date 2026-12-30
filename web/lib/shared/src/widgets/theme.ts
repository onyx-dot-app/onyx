import {
  ANSWER_CATEGORY_TOKENS,
  ANSWER_ROLE_TOKENS,
  paletteTokenName,
  type PaletteMode,
  type PaletteToken,
} from "./answerPalette";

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

/** Frame variables include the diagram colours and the compatibility aliases. */
export const WIDGET_TOKENS = {
  ...WIDGET_VARIABLE_TOKENS,
  "--diagram-node": ANSWER_ROLE_TOKENS.node,
  "--diagram-strong": ANSWER_ROLE_TOKENS.strong,
  "--answer-code-surface": {
    light: "background-tint-00",
    dark: "background-neutral-01",
  },
  "--font-voice": "font-ibm-plex-serif",
  // A hosted page's off-target value: an amber at 4.5:1 or more on a card.
  "--color-caution": { light: "neon-amber-90", dark: "theme-amber-05" },
} as const satisfies Record<string, PaletteToken>;

/** A hosted page fills its view, on the app's deepest background, so its
 * cards stand out more than a visual's do in an answer. */
export const HOSTED_PAGE_BACKGROUND_TOKEN = "background-tint-00";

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
  mode: WidgetThemeMode,
  page = false
) {
  const variables: WidgetVariables = {};
  // SAFETY: the keys of a constant object literal.
  for (const name of Object.keys(WIDGET_TOKENS) as Array<
    keyof typeof WIDGET_TOKENS
  >) {
    const source =
      page && name === "--color-background"
        ? HOSTED_PAGE_BACKGROUND_TOKEN
        : WIDGET_TOKENS[name];
    const value = token(paletteTokenName(source, mode));
    if (value && !UNSAFE_CSS_VALUE.test(value)) variables[name] = value;
  }
  return variables;
}

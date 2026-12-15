export type PaletteMode = "light" | "dark";

/** An Onyx design token name, without `--`: one for both modes, or one per mode. */
export type PaletteToken = string | Readonly<Record<PaletteMode, string>>;

/**
 * The colour roles of what the model draws in an answer (Mermaid diagrams
 * and visuals), each an Onyx design token. Both renderers map their own
 * settings from these, so a diagram and a visual in one answer match.
 */
export const ANSWER_ROLE_TOKENS = {
  text: "text-05",
  mutedText: "text-03",
  /** Connectors and arrows. */
  line: "text-03",
  /** The chat page behind the answer. */
  page: "background-tint-01",
  /** A panel or card a step above the page. */
  surface: { light: "background-tint-02", dark: "background-neutral-02" },
  /** A node or box. */
  node: { light: "background-tint-01", dark: "background-neutral-03" },
  /** An emphasized node. */
  strong: { light: "background-tint-03", dark: "background-neutral-04" },
  /** Outlines of nodes and controls. */
  border: { light: "border-02", dark: "border-03" },
  /** Hairlines: card edges, dividers and grid lines. */
  divider: { light: "border-01", dark: "border-02" },
  accent: "action-selection-05",
  /** Text on an accent fill, at 4.5:1 or more in both modes. */
  onAccent: "text-light-05",
  positive: "status-success-05",
  negative: "status-error-05",
  warning: "status-warning-05",
} as const satisfies Record<string, PaletteToken>;

/**
 * Category colours, in order. Each holds 3:1 or more against the page in
 * both modes, so a bar, line or slice stands out as a graphic.
 */
export const ANSWER_CATEGORY_TOKENS = [
  "theme-blue-05",
  "theme-purple-05",
  "theme-green-05",
  "neon-amber-80",
  "theme-red-05",
  "neon-cyan-80",
  "neon-magenta-80",
  "theme-orange-05",
] as const satisfies readonly PaletteToken[];

/** The token name of `token` in `mode`. */
export function paletteTokenName(
  token: PaletteToken,
  mode: PaletteMode
): string {
  return typeof token === "string" ? token : token[mode];
}

import { varsDark, varsLight } from "@onyx-ai/shared/native";
import {
  ANSWER_CATEGORY_TOKENS,
  ANSWER_ROLE_TOKENS,
  paletteTokenName,
  type PaletteMode,
} from "@/lib/appearance/answerPalette";

/** The opaque colour of a `#rrggbb[aa]` token over `#rrggbb` `under`. */
function over(colour: string, under: string): number[] {
  const channels = (hex: string) =>
    (hex.slice(1).match(/../g) ?? []).map((pair) => parseInt(pair, 16));
  const [r = 0, g = 0, b = 0, a = 255] = channels(colour);
  const base = channels(under);
  return [r, g, b].map(
    (channel, i) => channel * (a / 255) + (base[i] ?? 0) * (1 - a / 255)
  );
}

function contrast(a: number[], b: number[]): number {
  const luminance = (rgb: number[]) => {
    const [r = 0, g = 0, bl = 0] = rgb.map((value) => {
      const v = value / 255;
      return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return ((light ?? 0) + 0.05) / ((dark ?? 0) + 0.05);
}

const MODES: Array<[PaletteMode, Record<string, string>]> = [
  ["light", varsLight],
  ["dark", varsDark],
];

function value(vars: Record<string, string>, name: string): string {
  const found = vars[`--${name}`];
  if (!found) throw new Error(`--${name} has no value`);
  return found;
}

test.each(MODES)(
  "each category holds 3:1 against the page in %s mode",
  (mode, vars) => {
    const page = value(vars, paletteTokenName(ANSWER_ROLE_TOKENS.page, mode));
    const pageRgb = over(page, "#000000");
    expect(
      ANSWER_CATEGORY_TOKENS.filter(
        (token) => contrast(over(value(vars, token), page), pageRgb) < 3
      )
    ).toEqual([]);
  }
);

test.each(MODES)(
  "text on an accent fill and text on the page hold 4.5:1 in %s mode",
  (mode, vars) => {
    const name = (role: keyof typeof ANSWER_ROLE_TOKENS) =>
      value(vars, paletteTokenName(ANSWER_ROLE_TOKENS[role], mode));
    const page = name("page");
    const accent = over(name("accent"), page);
    const accentHex = `#${accent
      .map((channel) => Math.round(channel).toString(16).padStart(2, "0"))
      .join("")}`;
    expect(
      contrast(over(name("onAccent"), accentHex), accent)
    ).toBeGreaterThanOrEqual(4.5);
    for (const role of ["text", "mutedText"] as const)
      expect(
        contrast(over(name(role), page), over(page, "#000000"))
      ).toBeGreaterThanOrEqual(4.5);
  }
);

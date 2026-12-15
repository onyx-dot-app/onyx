import { varsLight } from "@onyx-ai/shared/native";
import {
  neutralColorsIssue,
  themeColorsCss,
  type ThemeColors,
} from "@/lib/settings/themeColors";

const NONE: ThemeColors = {
  background: null,
  text: null,
  primary: null,
  accent: null,
};

function varsIn(css: string, selector: string): Record<string, string> {
  const start = css.indexOf(`${selector}{`);
  const body = css.slice(start + selector.length + 1, css.indexOf("}", start));
  return Object.fromEntries(
    body
      .split(";")
      .filter(Boolean)
      .map((decl) => {
        const [name = "", value = ""] = decl.split(":");
        return [name, value];
      })
  );
}

function relativeLuminance(hex: string): number {
  const channels = [1, 3, 5].map((i) => {
    const s = parseInt(hex.slice(i, i + 2), 16) / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return (
    0.2126 * (channels[0] ?? 0) +
    0.7152 * (channels[1] ?? 0) +
    0.0722 * (channels[2] ?? 0)
  );
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [relativeLuminance(a), relativeLuminance(b)].sort(
    (x, y) => y - x
  );
  return ((hi ?? 0) + 0.05) / ((lo ?? 0) + 0.05);
}

const BOTH = "html:root,html.dark";

describe("themeColorsCss", () => {
  it("returns null when no valid color is set", () => {
    expect(themeColorsCss(NONE)).toBeNull();
    expect(
      themeColorsCss({ ...NONE, primary: "red", background: "#12345" })
    ).toBeNull();
  });

  it("rebuilds every neutral step between the background and text colors", () => {
    const css = themeColorsCss({
      ...NONE,
      background: "#fffaf0",
      text: "#2b0a0a",
    });
    const vars = varsIn(css ?? "", BOTH);

    expect(vars["--grey-00"]).toBe("#fffaf0");
    expect(vars["--grey-100"]).toBe("#2b0a0a");
    expect(vars["--alpha-grey-100-90"]).toBe("#2b0a0ae5");
    expect(vars["--alpha-grey-00-95"]).toBe("#fffaf0f2");
    const stockNeutrals = Object.keys(varsLight).filter((name) =>
      /^--(grey|tint|onyx-ink|onyx-chrome|alpha-grey-(100|00))-\d+$/.test(name)
    );
    expect(Object.keys(vars).sort()).toEqual(stockNeutrals.sort());
  });

  it("puts the more readable neutral on a primary fill", () => {
    const cardinal = varsIn(
      themeColorsCss({ ...NONE, primary: "#990000" }) ?? "",
      BOTH
    );
    const gold = varsIn(
      themeColorsCss({ ...NONE, primary: "#ffcc00" }) ?? "",
      BOTH
    );

    expect(cardinal["--theme-primary-05"]).toBe("#990000");
    expect(cardinal["--theme-primary-foreground"]).toBe("#ffffff");
    expect(gold["--theme-primary-foreground"]).toBe("#000000");
  });

  it("keeps a light accent readable as text in both modes", () => {
    const css = themeColorsCss({ ...NONE, accent: "#ffcc00" }) ?? "";
    const lightLink = varsIn(css, "html:root")["--action-text-link-05"] ?? "";
    const darkLink = varsIn(css, "html.dark")["--action-text-link-05"] ?? "";

    expect(contrast(lightLink, "#ffffff")).toBeGreaterThanOrEqual(4.5);
    expect(contrast(darkLink, "#000000")).toBeGreaterThanOrEqual(4.5);
    // Both selectors match <html> in dark mode, so the dark block must follow.
    expect(css.indexOf("html.dark{")).toBeGreaterThan(
      css.indexOf("html:root{")
    );
  });
});

describe("neutralColorsIssue", () => {
  it("accepts the stock pair and a branded pair", () => {
    expect(neutralColorsIssue("", "")).toBeNull();
    expect(neutralColorsIssue("#fffaf0", "#2b0a0a")).toBeNull();
  });

  it("rejects text lighter than the background, and a low-contrast pair", () => {
    expect(neutralColorsIssue("#000000", "#ffffff")).toBe("order");
    expect(neutralColorsIssue("#ffffff", "#990000")).toBe("contrast");
  });
});

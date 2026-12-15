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
  sidebar: null,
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

const LIGHT = "html:root";
const DARK = "html.dark";
const SIDEBAR_LIGHT =
  "html:root .opal-sidebar-root__column,html:root .opal-sidebar-root__overlay";
const SIDEBAR_DARK =
  "html.dark .opal-sidebar-root__column,html.dark .opal-sidebar-root__overlay";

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
    const vars = varsIn(css ?? "", LIGHT);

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
      LIGHT
    );
    const gold = varsIn(
      themeColorsCss({ ...NONE, primary: "#ffcc00" }) ?? "",
      DARK
    );

    expect(cardinal["--theme-primary-05"]).toBe("#990000");
    expect(cardinal["--theme-primary-foreground"]).toBe("#ffffff");
    expect(gold["--theme-primary-foreground"]).toBe("#000000");
  });

  it("lightens a dark primary in dark mode so the logo stands out", () => {
    const css = themeColorsCss({ ...NONE, primary: "#990000" }) ?? "";
    expect(varsIn(css, LIGHT)["--theme-primary-05"]).toBe("#990000");
    const dark = varsIn(css, DARK)["--theme-primary-05"] ?? "";
    expect(contrast(dark, "#000000")).toBeGreaterThanOrEqual(3);
  });

  it("keeps a light accent readable as text in both modes", () => {
    const css = themeColorsCss({ ...NONE, accent: "#ffcc00" }) ?? "";
    const lightLink = varsIn(css, LIGHT)["--action-text-link-05"] ?? "";
    const darkLink = varsIn(css, DARK)["--action-text-link-05"] ?? "";

    expect(contrast(lightLink, "#ffffff")).toBeGreaterThanOrEqual(4.5);
    expect(contrast(darkLink, "#000000")).toBeGreaterThanOrEqual(4.5);
    // Both selectors match <html> in dark mode, so the dark block must follow.
    expect(css.indexOf(`${DARK}{`)).toBeGreaterThan(css.indexOf(`${LIGHT}{`));
  });

  it("gives a dark sidebar light text in both modes", () => {
    const css = themeColorsCss({ ...NONE, sidebar: "#990000" }) ?? "";
    for (const selector of [SIDEBAR_LIGHT, SIDEBAR_DARK]) {
      const vars = varsIn(css, selector);
      expect(vars["--background-tint-02"]).toBe("#990000");
      expect(
        contrast((vars["--text-05"] ?? "").slice(0, 7), "#990000")
      ).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("turns a light sidebar dark in dark mode and keeps its hue", () => {
    const css = themeColorsCss({ ...NONE, sidebar: "#fff3c4" }) ?? "";
    const light = varsIn(css, SIDEBAR_LIGHT)["--background-tint-02"] ?? "";
    const dark = varsIn(css, SIDEBAR_DARK)["--background-tint-02"] ?? "";

    expect(light).toBe("#fff3c4");
    expect(relativeLuminance(dark)).toBeLessThan(0.05);
    expect(parseInt(dark.slice(1, 3), 16)).toBeGreaterThan(
      parseInt(dark.slice(5, 7), 16)
    );
  });

  it("swaps a primary that would vanish on the sidebar for the sidebar text", () => {
    const css =
      themeColorsCss({ ...NONE, primary: "#990000", sidebar: "#990000" }) ?? "";
    const vars = varsIn(css, SIDEBAR_LIGHT);
    expect(
      contrast(vars["--theme-primary-05"] ?? "", "#990000")
    ).toBeGreaterThanOrEqual(3);

    const kept =
      themeColorsCss({ ...NONE, primary: "#990000", sidebar: "#fff3c4" }) ?? "";
    expect(varsIn(kept, SIDEBAR_LIGHT)["--theme-primary-05"]).toBeUndefined();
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

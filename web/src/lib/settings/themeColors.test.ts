import { varsDark, varsLight } from "@onyx-ai/shared/native";
import {
  mergeThemeColors,
  themeColorsCss,
  type ThemeColors,
} from "@/lib/settings/themeColors";

const NONE: ThemeColors = { base: null, accent: null, contrast: null };
const LIGHT = "html:root";
const DARK = "html.dark";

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
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return (
    0.2126 * (channels[0] ?? 0) +
    0.7152 * (channels[1] ?? 0) +
    0.0722 * (channels[2] ?? 0)
  );
}

function contrast(a: string, b: string): number {
  const [hi = 0, lo = 0] = [relativeLuminance(a), relativeLuminance(b)].sort(
    (x, y) => y - x
  );
  return (hi + 0.05) / (lo + 0.05);
}

// `color` at `opacity` over `page`, as the browser paints it.
function paint(color: string, page: string, opacity: number): string {
  const channel = (i: number) => {
    const c = parseInt(color.slice(i, i + 2), 16);
    const p = parseInt(page.slice(i, i + 2), 16);
    return Math.round(p + (c - p) * opacity)
      .toString(16)
      .padStart(2, "0");
  };
  return `#${channel(1)}${channel(3)}${channel(5)}`;
}

// The page and text colors each mode ends up with.
function modeColors(css: string, selector: string) {
  const vars = varsIn(css, selector);
  const dark = selector === DARK;
  return {
    page: (dark ? vars["--grey-100"] : vars["--grey-00"]) ?? "",
    text: (dark ? vars["--grey-00"] : vars["--grey-100"]) ?? "",
  };
}

describe("themeColorsCss", () => {
  it("returns null when nothing valid is set", () => {
    expect(themeColorsCss(NONE)).toBeNull();
    expect(themeColorsCss({ ...NONE, base: "#12345", accent: "red" })).toBe(
      null
    );
  });

  it("reproduces the stock neutrals for a white base at full contrast", () => {
    const css = themeColorsCss({ ...NONE, base: "#ffffff" }) ?? "";
    for (const [selector, stock] of [
      [LIGHT, varsLight],
      [DARK, varsDark],
    ] as const) {
      const vars = varsIn(css, selector);
      for (const name of [
        "--grey-00",
        "--grey-100",
        "--grey-10",
        "--grey-90",
      ]) {
        expect(vars[name]).toBe(stock[name]);
      }
    }
  });

  it("shows a light base as picked in light mode and a dark page of its hue in dark mode", () => {
    const css = themeColorsCss({ ...NONE, base: "#fdf8ee" }) ?? "";
    const light = modeColors(css, LIGHT);
    const dark = modeColors(css, DARK);

    expect(light.page).toBe("#fdf8ee");
    expect(relativeLuminance(dark.page)).toBeLessThan(0.02);
    // Warm hue kept: red above blue.
    expect(parseInt(dark.page.slice(1, 3), 16)).toBeGreaterThan(
      parseInt(dark.page.slice(5, 7), 16)
    );
  });

  it("shows a dark base as picked in dark mode and a light page in light mode", () => {
    const css = themeColorsCss({ ...NONE, base: "#1a0f2e" }) ?? "";
    expect(modeColors(css, DARK).page).toBe("#1a0f2e");
    expect(relativeLuminance(modeColors(css, LIGHT).page)).toBeGreaterThan(0.6);
  });

  it("keeps body text at AAA on any base at any contrast", () => {
    for (const base of [
      "#990000",
      "#ffcc00",
      "#003366",
      "#fdf8ee",
      "#000000",
    ]) {
      for (const level of [0, 50, 100]) {
        const css = themeColorsCss({ ...NONE, base, contrast: level }) ?? "";
        for (const selector of [LIGHT, DARK]) {
          const { page, text } = modeColors(css, selector);
          expect(
            contrast(page, paint(text, page, 0.75))
          ).toBeGreaterThanOrEqual(6.9);
        }
      }
    }
  });

  it("lowers text contrast as the setting goes down", () => {
    const at = (level: number) => {
      const css = themeColorsCss({ ...NONE, contrast: level }) ?? "";
      const { page, text } = modeColors(css, LIGHT);
      return contrast(page, text);
    };
    expect(at(100)).toBeCloseTo(21, 0);
    expect(at(0)).toBeLessThan(at(50));
    expect(at(50)).toBeLessThan(at(100));
  });

  it("keeps button text readable on every primary fill", () => {
    const light = varsIn(
      themeColorsCss({ ...NONE, accent: "#777777" }) ?? "",
      LIGHT
    );
    const fg = light["--theme-primary-foreground"] ?? "";
    for (const step of ["04", "05", "06"]) {
      expect(
        contrast(light[`--theme-primary-${step}`] ?? "", fg)
      ).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("drives primary, selection and links from the accent in both modes", () => {
    const css = themeColorsCss({ ...NONE, accent: "#990000" }) ?? "";
    const light = varsIn(css, LIGHT);
    const dark = varsIn(css, DARK);

    expect(light["--theme-primary-05"]).toBe("#990000");
    expect(light["--theme-primary-foreground"]).toBe("#ffffff");
    expect(
      contrast(dark["--theme-primary-05"] ?? "", "#000000")
    ).toBeGreaterThanOrEqual(3);
    expect(
      contrast(dark["--action-text-link-05"] ?? "", "#000000")
    ).toBeGreaterThanOrEqual(4.5);
    // An accent alone leaves the stock neutrals in place.
    expect(light["--grey-00"]).toBeUndefined();
  });

  it("puts the dark block after the light block", () => {
    const css = themeColorsCss({ ...NONE, accent: "#ffcc00" }) ?? "";
    expect(css.indexOf(`${DARK}{`)).toBeGreaterThan(css.indexOf(`${LIGHT}{`));
  });
});

describe("themeColorsCss complete", () => {
  it("writes stock values for cleared fields so a preview hides the saved theme", () => {
    const css = themeColorsCss(NONE, true) ?? "";
    for (const [selector, stock] of [
      [LIGHT, varsLight],
      [DARK, varsDark],
    ] as const) {
      const vars = varsIn(css, selector);
      for (const name of ["--grey-00", "--tint-05", "--theme-primary-05"]) {
        expect(vars[name]).toBe(stock[name]);
      }
    }
  });
});

describe("mergeThemeColors", () => {
  it("takes each color the user set and the workspace's for the rest", () => {
    const workspace = { base: "#fdf8ee", accent: "#990000", contrast: 60 };
    expect(mergeThemeColors(workspace, NONE)).toEqual(workspace);
    expect(
      mergeThemeColors(workspace, { ...NONE, accent: "#003366", contrast: 0 })
    ).toEqual({ base: "#fdf8ee", accent: "#003366", contrast: 0 });
  });
});

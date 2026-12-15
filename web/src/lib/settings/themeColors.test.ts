import {
  DOCUMENT_THEME_SCOPE,
  themeColorsCss,
} from "@/lib/settings/themeColors";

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

const { light, dark } = DOCUMENT_THEME_SCOPE;

describe("themeColorsCss", () => {
  it("returns null when no valid color is set", () => {
    expect(
      themeColorsCss({ primary: null, accent: null }, DOCUMENT_THEME_SCOPE)
    ).toBeNull();
    expect(
      themeColorsCss({ primary: "red", accent: "#12345" }, DOCUMENT_THEME_SCOPE)
    ).toBeNull();
  });

  it("puts white text on a dark primary and black text on a light one", () => {
    const cardinal = themeColorsCss(
      { primary: "#990000", accent: null },
      DOCUMENT_THEME_SCOPE
    );
    const gold = themeColorsCss(
      { primary: "#ffcc00", accent: null },
      DOCUMENT_THEME_SCOPE
    );
    const both = `${light},${dark}`;

    expect(varsIn(cardinal ?? "", both)).toMatchObject({
      "--theme-primary-05": "#990000",
      "--theme-primary-foreground": "#ffffff",
    });
    expect(varsIn(gold ?? "", both)["--theme-primary-foreground"]).toBe(
      "#000000"
    );
  });

  it("keeps a light accent readable as text in both modes", () => {
    const css =
      themeColorsCss(
        { primary: null, accent: "#ffcc00" },
        DOCUMENT_THEME_SCOPE
      ) ?? "";
    const lightLink = varsIn(css, light)["--action-text-link-05"] ?? "";
    const darkLink = varsIn(css, dark)["--action-text-link-05"] ?? "";

    expect(contrast(lightLink, "#ffffff")).toBeGreaterThanOrEqual(4.5);
    expect(contrast(darkLink, "#000000")).toBeGreaterThanOrEqual(4.5);
    // Gold already reads on black, so dark mode keeps it as chosen.
    expect(darkLink).toBe("#ffcc00");
    // The dark block must follow the light one: both match <html> in dark mode.
    expect(css.indexOf(`${dark}{`)).toBeGreaterThan(css.indexOf(`${light}{`));
  });
});

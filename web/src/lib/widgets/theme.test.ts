/**
 * @jest-environment jsdom
 */
import { readWidgetFontFaces } from "@/lib/widgets/theme";
import {
  WIDGET_VARIABLE_TOKENS,
  widgetThemeVariables,
} from "@onyx-ai/shared/widgets";

describe("widgetThemeVariables", () => {
  const tokens: Record<string, string> = {
    "text-05": "#000000e6",
    "background-tint-01": "#fafafa",
    "background-tint-02": "#f5f5f5",
    "background-neutral-02": "#1a1a1a",
    "action-selection-05": "#286df8",
    "text-light-05": "#ffffff",
    "theme-blue-05": "#286df8",
    "font-interface": '"Hanken Grotesk", sans-serif',
    "radius-12": "0.75rem",
    "border-01": "red; } body { display: none",
  };
  const token = (name: string) => tokens[name] ?? "";

  test("gives each widget variable its token's value in the mode", () => {
    expect(widgetThemeVariables(token, "light")).toEqual({
      "--color-text": "#000000e6",
      "--diagram-node": "#fafafa",
      "--color-background": "#fafafa",
      "--color-surface": "#f5f5f5",
      "--color-accent": "#286df8",
      "--color-on-accent": "#ffffff",
      "--color-series-1": "#286df8",
      "--font-sans": '"Hanken Grotesk", sans-serif',
      "--radius": "0.75rem",
    });
    expect(widgetThemeVariables(token, "dark")["--color-surface"]).toBe(
      "#1a1a1a"
    );
  });

  test("a hosted page gets the app's deepest background", () => {
    const page = (name: string) =>
      name === "background-tint-00" ? "#ffffff" : token(name);
    expect(widgetThemeVariables(page, "light", true)).toMatchObject({
      "--color-background": "#ffffff",
      "--color-surface": "#f5f5f5",
    });
  });

  test("leaves out a value that could end its rule", () => {
    expect(widgetThemeVariables(token, "light")).not.toHaveProperty(
      "--color-border"
    );
  });

  test("names eight series colours", () => {
    expect(
      Object.keys(WIDGET_VARIABLE_TOKENS).filter((name) =>
        /^--color-series-\d$/.test(name)
      )
    ).toHaveLength(8);
  });
});

describe("readWidgetFontFaces", () => {
  afterEach(() => {
    document.head.innerHTML = "";
    document.documentElement.removeAttribute("style");
  });

  test("reads the rules again only when the fonts change", () => {
    document.documentElement.style.setProperty("--font-interface", "'Cached'");
    const style = document.createElement("style");
    style.textContent =
      "@font-face { font-family: 'Cached'; src: url(/a.woff2); }";
    document.head.appendChild(style);
    const sheets = jest.spyOn(document, "styleSheets", "get");
    const faces = readWidgetFontFaces();
    expect(faces).toContain("a.woff2");
    expect(readWidgetFontFaces()).toBe(faces);
    expect(sheets).toHaveBeenCalledTimes(1);

    document.documentElement.style.setProperty("--font-interface", "'Other'");
    readWidgetFontFaces();
    expect(sheets).toHaveBeenCalledTimes(2);
    sheets.mockRestore();
  });

  test("copies the interface font's faces with absolute URLs", () => {
    document.documentElement.style.setProperty(
      "--font-interface",
      "'__Hanken_abc', '__Hanken_Fallback_abc', sans-serif"
    );
    const style = document.createElement("style");
    style.textContent = [
      '@font-face { font-family: "__Hanken_abc"; src: url("/_next/static/media/hanken.woff2") format("woff2"); }',
      "@font-face { font-family: '__Other_xyz'; src: url(/_next/static/media/other.woff2); }",
      "body { color: red; }",
    ].join("\n");
    document.head.appendChild(style);

    const faces = readWidgetFontFaces();
    expect(faces).toContain(
      `url("${window.location.origin}/_next/static/media/hanken.woff2")`
    );
    expect(faces).not.toContain("other.woff2");
    expect(faces).not.toContain("color: red");
  });
});

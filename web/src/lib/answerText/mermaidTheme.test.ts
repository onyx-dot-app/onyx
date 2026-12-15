import { varsDark, varsLight } from "@onyx-ai/shared/native";
import {
  mermaidThemeConfig,
  mermaidThemeVariables,
} from "@/lib/answerText/mermaidTheme";

// The code panel's surface, as `styles.css` sets `--answer-code-surface`.
const SURFACE = {
  light: varsLight["--background-tint-00"] ?? "",
  dark: varsDark["--background-neutral-01"] ?? "",
};

function tokens(dark: boolean): (name: string) => string {
  const vars = dark ? varsDark : varsLight;
  return (name) =>
    name === "answer-code-surface"
      ? SURFACE[dark ? "dark" : "light"]
      : (vars[`--${name}`] ?? "");
}

/** WCAG contrast ratio of two `#rrggbb` colours. */
function contrast(a: string, b: string): number {
  const luminance = (hex: string) => {
    const [r = 0, g = 0, bl = 0] = (hex.slice(1).match(/../g) ?? []).map(
      (pair) => {
        const value = parseInt(pair, 16) / 255;
        return value <= 0.03928
          ? value / 12.92
          : ((value + 0.055) / 1.055) ** 2.4;
      }
    );
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return ((light ?? 0) + 0.05) / ((dark ?? 0) + 0.05);
}

const light = mermaidThemeVariables(tokens(false), {
  dark: false,
  fontFamily: "Hanken Grotesk",
});
const dark = mermaidThemeVariables(tokens(true), {
  dark: true,
  fontFamily: "Hanken Grotesk",
});

test("paints translucent tokens over the panel as opaque colours", () => {
  expect(light.background).toBe("#ffffff");
  expect(dark.background).toBe("#1a1a1a");
  expect(light.primaryTextColor).toBe("#1a1a1a");
  expect(dark.primaryTextColor).toBe("#f3f3f3");
  expect([light.darkMode, dark.darkMode]).toEqual([false, true]);
  expect(light.fontFamily).toBe("Hanken Grotesk");
  for (const variables of [light, dark]) {
    for (const [name, value] of Object.entries(variables)) {
      if (/color|bkg|background|border|^pie\d|^cScale\d/i.test(name)) {
        expect([name, value]).toEqual([
          name,
          expect.stringMatching(/^#[0-9a-f]{6}$/),
        ]);
      }
    }
  }
});

test("reads colours as the browser computes them", () => {
  const variables = mermaidThemeVariables(
    (name) =>
      name === "text-05" ? "rgba(0, 0, 0, 0.898)" : tokens(false)(name),
    { dark: false, fontFamily: "sans-serif" }
  );
  expect(variables.primaryTextColor).toBe("#1a1a1a");
});

test("a missing token is an error, not a guessed colour", () => {
  expect(() =>
    mermaidThemeVariables(
      (name) => (name === "border-02" ? "" : tokens(false)(name)),
      { dark: false, fontFamily: "sans-serif" }
    )
  ).toThrow("--border-02");
});

test.each([
  ["light", light],
  ["dark", dark],
])("every fill that holds text keeps 4.5:1 contrast in %s", (_, vars) => {
  const pairs: [string, string][] = [
    ["primaryColor", "primaryTextColor"],
    ["clusterBkg", "primaryTextColor"],
    ["noteBkgColor", "noteTextColor"],
    ["taskBkgColor", "taskTextColor"],
    ["activeTaskBkgColor", "taskTextColor"],
    ["critBkgColor", "taskTextColor"],
    ["doneTaskBkgColor", "taskTextColor"],
    ...Array.from({ length: 12 }, (_, index): [string, string] => [
      `cScale${index}`,
      `cScaleLabel${index}`,
    ]),
    ...Array.from({ length: 12 }, (_, index): [string, string] => [
      `pie${index + 1}`,
      "pieSectionTextColor",
    ]),
  ];
  expect(
    pairs.filter(
      ([fill, text]) => contrast(String(vars[fill]), String(vars[text])) < 4.5
    )
  ).toEqual([]);
});

test("gives neighbouring categories different colours", () => {
  const slices = Array.from(
    { length: 6 },
    (_, index) => light[`pie${index + 1}`]
  );
  expect(new Set(slices).size).toBe(6);
});

test("the theme draws grid lines, cluster titles and edge labels in panel colours", () => {
  const config = mermaidThemeConfig(tokens(true), {
    dark: true,
    fontFamily: "Hanken Grotesk",
  });
  expect(config.themeCSS).toContain(
    `.grid .tick line { stroke: ${config.themeVariables.gridColor}`
  );
  expect(config.themeCSS).toContain(
    `.edgeLabel .label rect, .edgeLabel rect.background { fill: #1a1a1a`
  );
  expect(config.gantt.useWidth).toBeGreaterThan(0);
});

import { varsDark, varsLight } from "@onyx-ai/shared/native";
import { mermaidThemeConfig } from "@/lib/answerText/mermaidTheme";
import { ANSWER_CODE_SURFACE } from "@tests/setup/mermaidTestUtils";

function tokens(dark: boolean): (name: string) => string {
  const vars = dark ? varsDark : varsLight;
  return (name) =>
    name === "answer-code-surface"
      ? ANSWER_CODE_SURFACE[dark ? "dark" : "light"]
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

const light = mermaidThemeConfig(tokens(false), {
  dark: false,
  fontFamily: "Hanken Grotesk",
}).themeVariables;
const dark = mermaidThemeConfig(tokens(true), {
  dark: true,
  fontFamily: "Hanken Grotesk",
}).themeVariables;

test.each([
  ["light", light],
  ["dark", dark],
])("every colour is opaque, on the panel's surface, in %s", (theme, vars) => {
  expect(vars.background).toBe(
    ANSWER_CODE_SURFACE[theme === "dark" ? "dark" : "light"]
  );
  expect(
    Object.entries(vars).filter(
      ([name, value]) =>
        /color|bkg|background|border|^pie\d|^cScale\d/i.test(name) &&
        !/^#[0-9a-f]{6}$/.test(String(value))
    )
  ).toEqual([]);
});

test("reads colours as the browser computes them", () => {
  const computed = mermaidThemeConfig(
    (name) =>
      name === "text-05" ? "rgba(0, 0, 0, 0.898)" : tokens(false)(name),
    { dark: false, fontFamily: "sans-serif" }
  ).themeVariables;
  expect(computed.primaryTextColor).toBe(light.primaryTextColor);
});

test("a missing token is an error, not a guessed colour", () => {
  expect(() =>
    mermaidThemeConfig(
      (name) => (name === "border-02" ? "" : tokens(false)(name)),
      { dark: false, fontFamily: "sans-serif" }
    )
  ).toThrow("--border-02");
});

test.each([
  ["light", light],
  ["dark", dark],
])("text keeps 4.5:1 contrast on the panel and every fill in %s", (_, vars) => {
  const pairs: [string, string][] = [
    ["background", "primaryTextColor"],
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

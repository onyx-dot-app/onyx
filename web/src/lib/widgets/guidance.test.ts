import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { WIDGET_VARIABLE_TOKENS } from "@/lib/widgets/theme";
import {
  WIDGET_LIBRARY_PATH,
  WIDGET_MORPH_LIBRARY,
} from "@/lib/widgets/document";

// The model's guidance for visuals teaches the widget variables and the
// library paths; this keeps it and the web in step.
const GUIDANCE_DIR = path.join(
  __dirname,
  "../../../../backend/onyx/tools/tool_implementations/widgets/guidance"
);

const { WIDGET_LIBRARIES, widgetLibrarySource } = jest.requireActual<{
  WIDGET_LIBRARIES: Record<string, [string, string]>;
  widgetLibrarySource: (name: string) => string;
}>("../../../tools/prepare-public-assets.cjs");

function guidanceText(): string {
  return readdirSync(GUIDANCE_DIR)
    .filter((file) => file.endsWith(".md"))
    .map((file) => readFileSync(path.join(GUIDANCE_DIR, file), "utf8"))
    .join("\n");
}

test("the guidance names exactly the web's widget variables", () => {
  expect(existsSync(GUIDANCE_DIR)).toBe(true);
  const text = guidanceText();
  // A template such as `--color-series-${i}` names a prefix, not a variable.
  const named = new Set(
    (text.match(/--(?:color|font|radius)[a-z0-9-]*/g) ?? []).filter(
      (name) => !name.endsWith("-")
    )
  );
  // "`--color-series-1` … `--color-series-8`" names the whole range.
  for (const [, prefix, first, last] of text.matchAll(
    /`(--[a-z-]+-)(\d+)` … `\1(\d+)`/g
  )) {
    for (let i = Number(first); i <= Number(last); i++)
      named.add(`${prefix}${i}`);
  }
  expect([...named].sort()).toEqual(Object.keys(WIDGET_VARIABLE_TOKENS).sort());
});

test("the guidance and the frame load exactly the libraries that the build serves", () => {
  const named = new Set(
    Array.from(
      guidanceText().matchAll(/\/widget-libs\/([A-Za-z0-9._-]+)/g),
      ([, name]) => `${WIDGET_LIBRARY_PATH}${name}`
    )
  );
  // The model never loads the morph library: each live frame does.
  expect(named.has(`${WIDGET_LIBRARY_PATH}${WIDGET_MORPH_LIBRARY}`)).toBe(
    false
  );
  named.add(`${WIDGET_LIBRARY_PATH}${WIDGET_MORPH_LIBRARY}`);
  expect([...named].sort()).toEqual(
    Object.keys(WIDGET_LIBRARIES)
      .map((name) => `${WIDGET_LIBRARY_PATH}${name}`)
      .sort()
  );
});

test("each served library comes from an installed package", () => {
  for (const name of Object.keys(WIDGET_LIBRARIES)) {
    expect(existsSync(widgetLibrarySource(name))).toBe(true);
  }
});

import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { WIDGET_VARIABLE_TOKENS } from "@/lib/widgets/theme";
import { WIDGET_LIBRARY_PATH } from "@/lib/widgets/document";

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
  const named = new Set(
    guidanceText().match(/--(?:color|font|radius)[a-z0-9-]*/g) ?? []
  );
  expect([...named].sort()).toEqual(Object.keys(WIDGET_VARIABLE_TOKENS).sort());
});

test("the guidance loads exactly the libraries that the build serves", () => {
  const named = new Set(
    Array.from(
      guidanceText().matchAll(/\/widget-libs\/([A-Za-z0-9._-]+)/g),
      ([, name]) => `${WIDGET_LIBRARY_PATH}${name}`
    )
  );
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

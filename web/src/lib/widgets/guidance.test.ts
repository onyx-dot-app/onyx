import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { BASE_STYLE, PAGE_STYLE } from "@/lib/widgets/baseStyle";
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";
import {
  WIDGET_TOKENS,
  WIDGET_VARIABLE_TOKENS,
  WIDGET_ICON_STYLES,
  WIDGET_LIBRARY_PATH,
  WIDGET_MORPH_LIBRARY,
} from "@onyx-ai/shared/widgets";

// The artifact skill's design guide teaches the frame's variables, classes,
// libraries, icons and functions; this keeps it and the web in step.
const GUIDANCE_DIR = path.join(
  __dirname,
  "../../../../backend/onyx/skills/builtin/artifact/guide"
);

const { WIDGET_LIBRARIES, WIDGET_ICONS, widgetLibrarySource } =
  jest.requireActual<{
    WIDGET_LIBRARIES: Record<string, [string, string]>;
    WIDGET_ICONS: { styles: string };
    widgetLibrarySource: (name: string) => string;
  }>("../../../tools/prepare-public-assets.cjs");

const HOSTED_PAGE_SKILL = path.join(
  __dirname,
  "../../../../backend/onyx/skills/builtin/artifact/SKILL.md"
);

function guidanceFiles(): string[] {
  return readdirSync(GUIDANCE_DIR)
    .filter((file) => file.endsWith(".md"))
    .map((file) => readFileSync(path.join(GUIDANCE_DIR, file), "utf8"));
}

function guidanceText(): string {
  return guidanceFiles().join("\n");
}

// "`tone-1` … `tone-8`" names the whole range.
function expandRanges(text: string, into: Set<string>): void {
  for (const [, prefix, first, last] of text.matchAll(
    /`([a-z-]+-)(\d+)` … `\1(\d+)`/g
  )) {
    for (let i = Number(first); i <= Number(last); i++)
      into.add(`${prefix}${i}`);
  }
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
  // Chart.js's date adapter also loads from a CDN link that the frame maps.
  named.add(`${WIDGET_LIBRARY_PATH}chartjs-adapter-date-fns.js`);
  expect([...named].sort()).toEqual(
    Object.keys(WIDGET_LIBRARIES)
      .map((name) => `${WIDGET_LIBRARY_PATH}${name}`)
      .sort()
  );
});

test("the frame loads the icon styles that the build serves", () => {
  expect(WIDGET_ICONS.styles).toBe(WIDGET_ICON_STYLES);
  expect(existsSync(widgetLibrarySource(WIDGET_ICONS.styles))).toBe(true);
});

test("each served library comes from an installed package", () => {
  for (const name of Object.keys(WIDGET_LIBRARIES)) {
    expect(existsSync(widgetLibrarySource(name))).toBe(true);
  }
});

test("each class that the guidance uses has a base style or its own", () => {
  const style = BASE_STYLE;
  const missing = guidanceFiles().flatMap((file) => {
    const used = new Set<string>();
    const fromTable = file.slice(file.indexOf("| Class |"));
    const table = fromTable.slice(0, fromTable.indexOf("\n\n"));
    if (file.includes("| Class |"))
      for (const [, cells] of table.matchAll(/^\| (.+?) \|/gm)) {
        for (const [, name] of cells!.matchAll(/`([a-z-]+)`/g)) used.add(name!);
        expandRanges(cells!, used);
      }
    for (const [, names] of file.matchAll(/\bclass="([^"$]*)"/g))
      for (const name of names!.split(/\s+/).filter(Boolean)) used.add(name);
    const own = new Set(
      Array.from(file.matchAll(/<style>([\s\S]*?)<\/style>/g)).flatMap(
        ([, rules]) =>
          Array.from(rules!.matchAll(/\.([a-z][a-z0-9-]*)/g), ([, n]) => n!)
      )
    );
    return [...used].filter(
      (name) =>
        name !== "ti" &&
        !name.startsWith("ti-") &&
        name !== "tone-" &&
        !own.has(name) &&
        !new RegExp(`\\.${name}(?![\\w-])`).test(style)
    );
  });
  expect(missing).toEqual([]);
});

test("the guidance names each helper class of the base style", () => {
  const text = guidanceText();
  const named = new Set(
    Array.from(text.matchAll(/[`."\s]([a-z][a-z0-9-]*)/g), ([, n]) => n!)
  );
  expandRanges(text, named);
  const helpers = new Set(
    Array.from(
      BASE_STYLE.replace(/url\([^)]*\)/g, "").matchAll(
        /\.([a-z][a-z0-9-]*)(?![\w-])/g
      ),
      ([, n]) => n!
    ).filter(
      // The frame supports the colour ramp and elicit form classes for
      // compatibility only; the guidance teaches tones and question forms.
      (name) =>
        !name.startsWith("onyx-") &&
        !name.startsWith("c-") &&
        !name.startsWith("elicit")
    )
  );
  expect(helpers.size).toBeGreaterThan(30);
  expect([...helpers].filter((name) => !named.has(name))).toEqual([]);
});

test("each icon that the guidance names is in the icon font", () => {
  const styles = readFileSync(widgetLibrarySource(WIDGET_ICONS.styles), "utf8");
  const icons = new Set(
    Array.from(
      guidanceText().matchAll(/\bti-[a-z0-9]+(?:-[a-z0-9]+)*/g),
      ([name]) => name
    )
  );
  expect(icons.size).toBeGreaterThan(10);
  expect(
    [...icons].filter((name) => !styles.includes(`.${name}:before`))
  ).toEqual([]);
});

test("the guidance names exactly the frame's window.onyx functions", () => {
  const declaration = WIDGET_BRIDGE_SCRIPT.slice(
    WIDGET_BRIDGE_SCRIPT.indexOf('Object.defineProperty(window, "onyx"')
  );
  const api = declaration.slice(declaration.indexOf("Object.freeze({"));
  // Members sit at the object's own indent; a getter's body sits deeper.
  const found = Array.from(
    api
      .slice(0, api.indexOf("})"))
      .matchAll(/^(\s+)(?:get )?([a-zA-Z]+)(?:\(\)|:)/gm),
    ([, indent, name]) => ({ depth: indent!.length, name: name! })
  );
  const depth = Math.min(...found.map((member) => member.depth));
  const members = new Set(
    found.filter((m) => m.depth === depth).map((m) => m.name)
  );
  const named = new Set(
    Array.from(
      guidanceText().matchAll(/\bonyx\.([a-zA-Z]+)|\b(openLink)\(/g),
      ([, member, global]) => (member ?? global)!
    )
  );
  expect(members.size).toBeGreaterThan(3);
  // The artifact skill names the saved data and the data requests, which
  // only a page has. Only saved visuals send a prompt; the skill says that a
  // page cannot.
  named.add("sendPrompt");
  expect([...named, "data", "request"].sort()).toEqual([...members].sort());
  expect(readFileSync(HOSTED_PAGE_SKILL, "utf8")).toContain("onyx.request(");
  expect(guidanceText()).toContain("openLink(");
  for (const global of ["sendPrompt", "openLink"]) {
    expect(WIDGET_BRIDGE_SCRIPT).toContain(
      `Object.defineProperty(window, "${global}"`
    );
  }
});

test("the artifact skill names exactly the functions of a page's onyx.data", () => {
  const declaration = WIDGET_BRIDGE_SCRIPT.slice(
    WIDGET_BRIDGE_SCRIPT.indexOf("var pageData = Object.freeze({")
  );
  const members = Array.from(
    declaration
      .slice(0, declaration.indexOf("\n  });"))
      .matchAll(/^ {4}([a-z]+): function/gm),
    ([, name]) => name!
  );
  const named = new Set(
    Array.from(
      readFileSync(HOSTED_PAGE_SKILL, "utf8").matchAll(
        /\bonyx\.data\.([a-zA-Z]+)/g
      ),
      ([, name]) => name!
    )
  );
  expect(members.length).toBeGreaterThan(3);
  expect([...named].sort()).toEqual([...members].sort());
});

test("the artifact skill or the guidance names each class of the page look, and the skill's checker knows it", () => {
  const taught = readFileSync(HOSTED_PAGE_SKILL, "utf8") + guidanceText();
  const checker = readFileSync(
    path.join(path.dirname(HOSTED_PAGE_SKILL), "scripts/check_page.js"),
    "utf8"
  );
  const known = new Set(
    Array.from(
      /ONYX_CLASSES = new Set\(\[([\s\S]*?)\]\)/
        .exec(checker)![1]!
        .matchAll(/"([a-z-]+)"/g),
      ([, name]) => name!
    )
  );
  const classes = new Set(
    Array.from(
      PAGE_STYLE.matchAll(/\.([a-z][a-z0-9-]*)(?![\w-])/g),
      ([, name]) => name!
    ).filter((name) => !name.startsWith("onyx-"))
  );
  expect(classes.size).toBeGreaterThan(15);
  expect(
    [...classes].filter(
      (name) => !new RegExp(`[\`\\s"]${name}(?![\\w-])`).test(taught)
    )
  ).toEqual([]);
  expect([...classes].filter((name) => !known.has(name))).toEqual([]);
});

test("each variable that the artifact skill names is one of the frame's, or the page look defines it", () => {
  const named = new Set(
    readFileSync(HOSTED_PAGE_SKILL, "utf8").match(/--[a-z][a-z0-9-]*/g)
  );
  expect(named).toContain("--color-caution");
  expect(
    [...named].filter(
      (name) => !(name in WIDGET_TOKENS) && !PAGE_STYLE.includes(`${name}:`)
    )
  ).toEqual([]);
});

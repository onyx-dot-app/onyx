import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import postcss from "postcss";

const WEB_DIR = path.join(__dirname, "../../..");
// Few on a page, or cheap to restyle.
const ALLOWED_TAGS = ["html", "body", "svg"];

function cssFiles(dir: string): string[] {
  return readdirSync(path.join(WEB_DIR, dir), { recursive: true })
    .map((file) => path.join(dir, String(file)))
    .filter((file) => file.endsWith(".css"));
}

/** Splits at the separators that are not inside brackets. */
function splitOutside(text: string, separator: RegExp): string[] {
  const parts = [""];
  let depth = 0;
  for (const char of text) {
    if (/[([]/.test(char)) depth++;
    if (/[)\]]/.test(char)) depth--;
    if (depth === 0 && separator.test(char)) parts.push("");
    else parts[parts.length - 1] += char;
  }
  return parts.map((part) => part.trim()).filter(Boolean);
}

/** The compound selector that picks the elements. */
function targetOf(selector: string): string {
  return splitOutside(selector, /[\s>+~]/).at(-1) ?? "";
}

/**
 * Whether the browser looks up a compound by class, id or attribute. For
 * `td:is(.a)` it looks up every `td`; for `:is(.a, td)` also.
 */
function isNamed(compound: string): boolean {
  // "&" keeps the part before the first pseudo-class when it is empty.
  const [element = "", ...pseudos] = splitOutside(`&${compound}`, /:/);
  let own = element.slice(1);
  const lists: string[] = [];
  for (const pseudo of pseudos) {
    const [, name, list, rest] =
      /^([\w-]+)(?:\(([^]*)\))?([^]*)$/.exec(pseudo) ?? [];
    if (list && (name === "is" || name === "where")) lists.push(list);
    own += rest ?? "";
  }
  if (own) return /[.#[]/.test(own) || ALLOWED_TAGS.includes(own);
  return lists.some((list) =>
    splitOutside(list, /,/).every((item) => isNamed(targetOf(item)))
  );
}

/** The selectors with `:has()` before a target that has no name. */
function unnamedTargets(css: string): string[] {
  const found: string[] = [];
  postcss.parse(css).walkRules((rule) => {
    for (const selector of rule.selectors) {
      const target = targetOf(selector);
      const before = selector.slice(0, selector.lastIndexOf(target));
      if (before.includes(":has(") && !isNamed(target)) {
        found.push(selector.replace(/\s+/g, " "));
      }
    }
  });
  return found;
}

it("finds a :has() rule whose target has no class, id or attribute", () => {
  const css = `
    .a:has(.b) > *, .a:has(.b) .c {}
    .a:is(:hover, :has(:focus-visible)) > .b > * {}
    .a:has(.b) > td {}
    .a:has(.b) > td:is(.c, .d) {}
    .a:has(.b) > :is(.c, .d[data-e="f"]) {}
    .a:has(.b) > :is(.c, td) {}
    .a:has(.b) > :is(
      .c,
      td
    ) {}
    .a:has(.b) > :is(.c, td):not(.d) {}
    .a:has(.b) > :is(.c, .d):not(:hover) {}
    .a:has(.b) :is(.c td, .d) {}
    .a:has(.b) :is(.c > .d, td .e) {}
    .a:has(.b) > :not(:hover).c:not(:active) {}
    .a:has(.b) > :not(.c) {}
    .a:has(.b) > [data-c]:not(:hover) {}
    .a:has(.b) > .c > svg {}
    .a > :has(.b) {}
    .a > * {}
  `;
  expect(unnamedTargets(css)).toEqual([
    ".a:has(.b) > *",
    ".a:is(:hover, :has(:focus-visible)) > .b > *",
    ".a:has(.b) > td",
    ".a:has(.b) > td:is(.c, .d)",
    ".a:has(.b) > :is(.c, td)",
    ".a:has(.b) > :is( .c, td )",
    ".a:has(.b) > :is(.c, td):not(.d)",
    ".a:has(.b) :is(.c td, .d)",
    ".a:has(.b) > :not(.c)",
  ]);
});

// Chromium restyles every element that such a target can match, on the whole
// page and on each DOM change, also when nothing matches the rule. Name the
// target, or set a variable on a named parent and read it in the children.
it("names the target of each :has() rule in the app's CSS", () => {
  const found = [...cssFiles("src"), ...cssFiles("lib/opal/src")].flatMap(
    (file) =>
      unnamedTargets(readFileSync(path.join(WEB_DIR, file), "utf8")).map(
        (selector) => `${file}: ${selector}`
      )
  );
  expect(found).toEqual([]);
});

import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";

const WEB_DIR = path.join(__dirname, "../../..");
const PAGE_ELEMENT =
  /(^|[(,\s\]])(html|body|:root|\.dark|\*)(?![\w-])|\.opal-root-layout(__app|__main)?(?![\w-])/;
// `__main:has(> [data-bleed-bottom])` looks only at the area's first two levels.
const ALLOWED = [".opal-root-layout__main"];

function cssFiles(dir: string): string[] {
  return readdirSync(path.join(WEB_DIR, dir), { recursive: true })
    .map((file) => path.join(dir, String(file)))
    .filter((file) => file.endsWith(".css"));
}

/** The compound selector that each `:has()` in the CSS belongs to. */
function hasSubjects(css: string): string[] {
  const source = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const subjects: string[] = [];
  let start = 0;
  let depth = 0;
  for (let i = 0; i < source.length; i++) {
    const char = source[i]!;
    if (source.startsWith(":has(", i)) subjects.push(source.slice(start, i));
    if (/[([]/.test(char)) depth++;
    else if (/[)\]]/.test(char)) depth--;
    else if (depth === 0 && /[\s,>+~{};]/.test(char)) start = i + 1;
  }
  return subjects;
}

function pageSubjects(css: string): string[] {
  return hasSubjects(css).filter(
    (subject) =>
      !ALLOWED.includes(subject) &&
      (subject === "" || PAGE_ELEMENT.test(subject))
  );
}

it("finds a page element that is the subject of :has()", () => {
  const css = `
    html:has(.a) body, :root:not([dir="rtl"]):has(#b) .c, .d {}
    :is(html, body):has(.e) {}
    .opal-root-layout:has(.f) .g {}
    .dark:has(.g) .h {}
    [data-a].dark:has(.g) .h {}
    .card:has(.h) {}
    :root:not([dir="rtl"]) > head:has(#b) ~ body .c {}
    html .card:is(:hover, :has(:focus-visible)) {}
  `;
  expect(pageSubjects(css)).toEqual([
    "html",
    ':root:not([dir="rtl"])',
    ":is(html, body)",
    ".opal-root-layout",
    ".dark",
    "[data-a].dark",
  ]);
});

// The browser computes the style of the whole page again on each DOM change
// when a page element is the subject. Set an attribute on <html> instead, or use
// `head:has() ~ body` for an element in <head>.
it("has no :has() on a page element in the app's CSS", () => {
  const found = [...cssFiles("src"), ...cssFiles("lib/opal/src")].flatMap(
    (file) =>
      pageSubjects(readFileSync(path.join(WEB_DIR, file), "utf8")).map(
        (subject) => `${file}: ${subject}:has()`
      )
  );
  expect(found).toEqual([]);
});

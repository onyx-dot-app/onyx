#!/usr/bin/env node
// Checks an HTML file against what a hosted page can do in Onyx's frame.
// Usage: node check_page.js <file.html>. Exits 1 when it prints an error.
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const MAX_BYTES = 5 * 1024 * 1024;
const LIBRARIES = [
  "/widget-libs/chart.js",
  "/widget-libs/chartjs-adapter-date-fns.js",
  "/widget-libs/d3.js",
];
// CDN addresses of the same libraries, which the frame points at its copies.
const MAPPED_CDN =
  /^https?:\/\/(?:cdnjs\.cloudflare\.com\/ajax\/libs\/(?:Chart\.js|chartjs-adapter-date-fns|d3)\/|(?:cdn\.jsdelivr\.net\/npm|unpkg\.com)\/(?:chart\.js|chartjs-adapter-date-fns|d3)(?=[@/]|$))/i;

// Matched against script code without its comments and string contents.
const SCRIPT_RULES = [
  [/\bfetch\s*\(/, "fetch does not work in a hosted page. Put the data in the file."],
  [/\bXMLHttpRequest\b/, "XMLHttpRequest does not work in a hosted page. Put the data in the file."],
  [/\bnew\s+(?:WebSocket|EventSource)\b/, "A hosted page has no network. Put the data in the file."],
  [/\bnavigator\s*\.\s*sendBeacon\b/, "sendBeacon does not work in a hosted page."],
  [/\b(?:localStorage|sessionStorage|indexedDB)\b/, "Browser storage throws in a hosted page. Keep state in script variables."],
  [/\bdocument\s*\.\s*cookie\b/, "Cookies throw in a hosted page. Keep state in script variables."],
  [/\blocation\s*(?:=[^=]|\.\s*(?:href\s*=[^=]|hash\s*=[^=]|assign\s*\(|replace\s*\(|reload\s*\())/, "A page that navigates stops. Change the page in place."],
  [/\bhistory\s*\.\s*(?:pushState|replaceState|back|go)\s*\(/, "The page has no address of its own to change. Keep state in script variables."],
  [/\bwindow\s*\.\s*open\s*\(/, "window.open stops the page. Use a link: <a href=\"https://…\">."],
  [/(?:^|[^.\w$])(?:alert|confirm|prompt)\s*\(/, "alert, confirm and prompt show nothing. Show the message in the page."],
  [/\bsendPrompt\s*\(/, "sendPrompt does nothing in a hosted page. Remove it."],
  [/(?:^|[^.\w$])import\s*(?:\(|[\w{*"'])/, "A page is one file: import does not load another."],
];
const BASE_ELEMENTS = new Set([
  "html", "body", "button", "input", "select", "textarea", "table", "thead",
  "tbody", "tr", "th", "td", "h1", "h2", "h3", "h4", "p", "a", "code", "small",
  "label", "canvas",
]);
const ONYX_CLASSES = new Set([
  "card", "grid", "tile", "stat", "label", "chart", "slider-row", "primary",
  "quiet", "swatch", "question", "options", "option", "actions",
]);
const FIXED_COLOR = /#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})\b|\b(?:rgb|hsl)a?\(/gi;

const file = process.argv[2];
if (!file) {
  console.error("usage: node check_page.js <file.html>");
  process.exit(2);
}

const errors = [];
const warnings = [];
const lineOf = (text, index) => text.slice(0, index).split("\n").length;
// Keeps the length and the line breaks, so positions still give line numbers.
const blank = (text) => text.replace(/[^\n]/g, " ");

let html = "";
try {
  html = fs.readFileSync(file, "utf8");
} catch (cause) {
  console.error(`error: cannot read ${file}: ${cause.message}`);
  process.exit(2);
}

if (!/\.html?$/i.test(path.basename(file)))
  errors.push("The file name must end in .html.");
const bytes = Buffer.byteLength(html);
if (bytes > MAX_BYTES)
  errors.push(`The file is ${(bytes / 1048576).toFixed(1)} MiB. A hosted page can have at most 5 MiB.`);

const source = html.replace(/<!--[\s\S]*?-->/g, blank);

for (const match of source.matchAll(/<script\b([^>]*)>/gi)) {
  const src = /\bsrc\s*=\s*["']?([^"'\s>]+)/i.exec(match[1]);
  if (!src) continue;
  if (LIBRARIES.includes(src[1]) || MAPPED_CDN.test(src[1])) continue;
  errors.push(`line ${lineOf(source, match.index)}: the script ${src[1]} does not load. Only ${LIBRARIES.join(", ")} load.`);
}
for (const match of source.matchAll(/<link\b[^>]*\bhref\s*=\s*["']?([^"'\s>]+)[^>]*>/gi))
  errors.push(`line ${lineOf(source, match.index)}: the linked file ${match[1]} does not load. Use the Onyx classes and a <style> element.`);
for (const match of source.matchAll(/<(img|video|audio|source|iframe|embed|object)\b[^>]*\b(?:src|data)\s*=\s*["']?([^"'\s>]+)/gi)) {
  if (/^(?:data:|blob:|#)/i.test(match[2])) continue;
  errors.push(`line ${lineOf(source, match.index)}: <${match[1].toLowerCase()}> cannot load ${match[2]}. Use inline SVG or a data: URL.`);
}
for (const match of source.matchAll(/<form\b[^>]*\baction\s*=/gi))
  errors.push(`line ${lineOf(source, match.index)}: a form cannot send its fields anywhere. Remove action, and handle the submit event.`);

function checkColors(text, start, where) {
  for (const color of text.matchAll(FIXED_COLOR)) {
    if (/light-dark\([^)]*$/.test(text.slice(0, color.index))) continue;
    warnings.push(`line ${lineOf(source, start + color.index)}: the fixed color ${color[0]} in ${where} does not follow light and dark mode. Use a theme variable, a tone or light-dark().`);
  }
}

let firstChart = -1;
let chartTheme = -1;
for (const match of source.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
  const code = match[2];
  const start = match.index + match[0].indexOf(code);
  if (/\btype\s*=\s*["']?application\/json/i.test(match[1])) {
    try {
      JSON.parse(code);
    } catch (cause) {
      errors.push(`line ${lineOf(source, start)}: the JSON data does not parse: ${cause.message}`);
    }
    continue;
  }
  if (!code.trim()) continue;
  if (!/\btype\s*=\s*["']?module/i.test(match[1])) {
    try {
      new vm.Script(code);
    } catch (cause) {
      errors.push(`line ${lineOf(source, start)}: the script has a syntax error: ${cause.message}`);
    }
  }
  for (const text of code.matchAll(/(["'`])((?:\\.|(?!\1)[^\\\n])*)\1/g))
    checkColors(text[2], start + text.index + 1, "a script");
  const bare = code
    .replace(/\/\*[\s\S]*?\*\//g, blank)
    .replace(/(^|[^:\\])\/\/[^\n]*/g, (comment, before) => before + blank(comment.slice(before.length)))
    .replace(/(["'`])((?:\\.|(?!\1)[^\\\n])*)\1/g, (text) => text[0] + blank(text.slice(1, -1)) + text[0]);
  const chart = bare.search(/\bnew\s+Chart\s*\(/);
  if (chart >= 0 && firstChart < 0) firstChart = start + chart;
  const theme = bare.search(/\bapplyChartTheme\s*\(/);
  if (theme >= 0 && chartTheme < 0) chartTheme = start + theme;
  for (const [pattern, message] of SCRIPT_RULES) {
    const found = pattern.exec(bare);
    if (found) errors.push(`line ${lineOf(source, start + found.index)}: ${message}`);
  }
}
if (firstChart >= 0 && (chartTheme < 0 || chartTheme > firstChart))
  errors.push(`line ${lineOf(source, firstChart)}: call onyx.applyChartTheme(Chart) once before the first chart, so charts take the Onyx look.`);
if (firstChart >= 0 && !/<script\b[^>]*\bsrc\s*=\s*["']?[^"'\s>]*chart(?:\.umd)?(?:\.min)?\.js/i.test(source))
  errors.push('Load Chart.js with <script src="/widget-libs/chart.js"></script> before the script that uses it.');

for (const match of source.matchAll(/<style\b[^>]*>([\s\S]*?)<\/style>/gi)) {
  const css = match[1].replace(/\/\*[\s\S]*?\*\//g, blank);
  const start = match.index + match[0].indexOf(match[1]);
  for (const found of css.matchAll(/@import\b|url\(\s*["']?(?!data:|#)[^)"']+/gi))
    errors.push(`line ${lineOf(source, start + found.index)}: CSS cannot load another file (${found[0].trim()}).`);
  for (const rule of css.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
    const selectors = rule[1].trim();
    const body = start + rule.index + rule[1].length + 1;
    checkColors(rule[2], body, "a style rule");
    if (!selectors || selectors.startsWith("@")) continue;
    for (const selector of selectors.split(",")) {
      // The last part of a selector names the element that the rule styles.
      const last = selector.trim().split(/[\s>+~]+/).pop() || "";
      const element = /^[a-z][a-z0-9]*/i.exec(last);
      const classes = [...last.matchAll(/\.([\w-]+)/g)].map((found) => found[1]);
      const own = classes.some((name) => !ONYX_CLASSES.has(name) && !/^tone-\d$/.test(name));
      if (own || last.includes("#")) continue;
      if ((element && BASE_ELEMENTS.has(element[0].toLowerCase())) || classes.length)
        warnings.push(`line ${lineOf(source, start + rule.index)}: the rule for "${selector.trim()}" changes the Onyx look of that element. Give the element your own class and style the class.`);
    }
  }
}
for (const match of source.matchAll(/\bstyle\s*=\s*(["'])([\s\S]*?)\1/gi))
  checkColors(match[2], match.index, "a style attribute");

if (!/<title\b[^>]*>\s*\S/i.test(source)) warnings.push("The page has no <title>.");
if (!/<h1\b/i.test(source)) warnings.push("The page has no <h1> that names its subject.");
if (!/<main\b/i.test(source)) warnings.push('The page has no <main class="page"> container.');

for (const message of errors) console.log(`error: ${message}`);
for (const message of warnings) console.log(`warning: ${message}`);
if (errors.length === 0)
  console.log(`ok: ${path.basename(file)} is ${(bytes / 1024).toFixed(0)} KB${warnings.length ? `, with ${warnings.length} warning(s)` : ""}.`);
process.exit(errors.length ? 1 : 0);

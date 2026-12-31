#!/usr/bin/env node
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const MIB = 1024 * 1024;
const MAX_BYTES = 5 * MIB;
const LIBRARIES = [
  "/widget-libs/chart.js",
  "/widget-libs/chartjs-adapter-date-fns.js",
  "/widget-libs/d3.js",
];
// The frame's own icon stylesheet, which a page already has.
const ICON_STYLES = "/widget-libs/tabler-icons.css";
// CDN addresses of the same libraries, which the frame points at its copies.
const MAPPED_CDN =
  /^https?:\/\/(?:cdnjs\.cloudflare\.com\/ajax\/libs\/(?:Chart\.js|chartjs-adapter-date-fns|d3)\/|(?:cdn\.jsdelivr\.net\/npm|unpkg\.com)\/(?:chart\.js|chartjs-adapter-date-fns|d3)(?=[@/]|$))/i;
const CHART_LIBRARY = /(?:^|\/)chart(?:\.umd)?(?:\.min)?\.js/i;

// A comment or a string of script code. One pass from the left, so a comment
// mark inside a string is text, and a quote inside a comment opens no string.
const TOKEN = /\/\*[\s\S]*?\*\/|(?<!\\)\/\/[^\n]*|`(?:\\[\s\S]|[^\\`])*`|(["'])(?:\\.|(?!\1)[^\\\n])*\1/g;
const NO_FORMS = "a form does not submit in a published artifact, so its submit event never fires. Use a click handler on a <button type=\"button\">.";
const DATA_SOURCES = " Put the data in the file, or read an app's data with a data request (onyx.request).";
// Matched against script code without its comments and string contents.
const SCRIPT_RULES = [
  [/\bfetch\s*\(/, "fetch does not work in a published artifact." + DATA_SOURCES],
  [/\bXMLHttpRequest\b/, "XMLHttpRequest does not work in a published artifact." + DATA_SOURCES],
  [/\bnew\s+(?:WebSocket|EventSource)\b/, "A published artifact has no network." + DATA_SOURCES],
  [/\bnavigator\s*\.\s*sendBeacon\b/, "sendBeacon does not work in a published artifact."],
  [/\b(?:localStorage|sessionStorage|indexedDB)\b/, "Browser storage throws in a published artifact. Keep state in script variables, or in the page's saved data with onyx.data."],
  [/\bdocument\s*\.\s*cookie\b/, "Cookies throw in a published artifact. Keep state in script variables, or in the page's saved data with onyx.data."],
  [/(?<![.\w$])(?<!\b(?:const|let|var)\s+)(?:(?:window|document|self|top|parent)\s*\.\s*)?location\s*(?:=[^=]|\.\s*(?:href\s*=[^=]|assign\s*\(|replace\s*\(|reload\s*\())/, "A page that navigates stops. Change the page in place."],
  [/\bhistory\s*\.\s*(?:pushState|replaceState|back|go)\s*\(/, "The page has no address of its own to change. Keep state in script variables."],
  [/\bwindow\s*\.\s*open\s*\(/, "window.open opens nothing in a published artifact. Use a link: <a href=\"https://…\">."],
  [/\.\s*onsubmit\s*=[^=]/, NO_FORMS],
  [/(?<![.\w$])(?:window\s*\.\s*)?(?:alert|confirm|prompt)\s*\(/, "alert, confirm and prompt show nothing. Show the message in the page."],
  [/\bsendPrompt\s*\(/, "sendPrompt does nothing in a published artifact. Remove it."],
  [/(?<![.\w$])import\b\s*(?:\(|[\w{*"'])/, "A page is one file: import does not load another."],
];
// The elements and classes that the frame's stylesheet styles.
const BASE_ELEMENTS = new Set([
  "html", "body", "button", "input", "select", "textarea", "table", "th", "td",
  "h1", "h2", "h3", "h4", "p", "code", "small", "label",
]);
const ONYX_CLASSES = new Set([
  "card", "grid", "tile", "stat", "label", "chart", "slider-row", "primary",
  "quiet", "swatch", "question", "options", "option", "actions", "page",
  "display", "pill", "dashed", "note", "list", "legend", "num", "start",
]);
const LIGHT_DARK = /light-dark\((?:[^()]|\([^()]*\))*\)/gi;
const FIXED_COLOR = /#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})\b|\b(?:rgb|hsl)a?\(/gi;
// A color name is an ordinary word in a script's text, so only CSS is checked.
const NAMED_COLOR = /(?<![-\w])(?:white|black|red|green|blue|gr[ae]y|orange|yellow|purple|pink)(?![-\w(])/gi;

const file = process.argv[2];
if (!file) {
  console.error("usage: node check_page.js <file.html>");
  process.exit(2);
}

let html = "";
try {
  html = fs.readFileSync(file, "utf8");
} catch (cause) {
  console.error(`error: cannot read ${file}: ${cause.message}`);
  process.exit(2);
}

const errors = [];
const warnings = [];
// Keeps the length and the line breaks, so positions still give line numbers.
const blank = (text) => text.replace(/[^\n]/g, " ");
// A comment mark inside a script or a style is its text, so those stay whole.
const source = html.replace(/<(script|style)\b[\s\S]*?<\/\1>|<!--[\s\S]*?-->/gi, (found) => (found.startsWith("<!--") ? blank(found) : found));
// A script's text is not markup, and its code has its own checks.
const markup = source.replace(/(<script\b[^>]*>)([\s\S]*?)(?=<\/script>)/gi, (tag, open, code) => open + blank(code));
const lineOf = (index) => source.slice(0, index).split("\n").length;

if (!/\.html?$/i.test(path.basename(file)))
  errors.push("The file name must end in .html or .htm.");
const bytes = Buffer.byteLength(html);
if (bytes > MAX_BYTES)
  errors.push(`The file is ${(bytes / MIB).toFixed(1)} MiB. An artifact can have at most ${MAX_BYTES / MIB} MiB.`);

for (const match of markup.matchAll(/<link\b[^>]*\bhref\s*=\s*["']?([^"'\s>]+)[^>]*>/gi)) {
  if (match[1] === ICON_STYLES) continue;
  errors.push(`line ${lineOf(match.index)}: the linked file ${match[1]} does not load. Use the Onyx classes and a <style> element.`);
}
for (const match of markup.matchAll(/<(img|video|audio|source|iframe|embed|object)\b[^>]*\b(?:src|data)\s*=\s*["']?([^"'\s>]+)/gi)) {
  const tag = match[1].toLowerCase();
  const frame = tag === "iframe" || tag === "embed" || tag === "object";
  if (!frame && /^(?:data:|blob:|#)/i.test(match[2])) continue;
  errors.push(`line ${lineOf(match.index)}: <${tag}> cannot load ${match[2]}. ${frame ? "A page is one document, with no frame in it." : "Use inline SVG or a data: URL."}`);
}
for (const match of markup.matchAll(/<form\b[^>]*\b(?:action|onsubmit)\s*=/gi))
  errors.push(`line ${lineOf(match.index)}: ${NO_FORMS}`);

function checkColors(text, start, where, css) {
  const fixed = text.replace(LIGHT_DARK, blank);
  for (const pattern of css ? [FIXED_COLOR, NAMED_COLOR] : [FIXED_COLOR])
    for (const color of fixed.matchAll(pattern))
      warnings.push(`line ${lineOf(start + color.index)}: the fixed color ${color[0]} in ${where} does not follow light and dark mode. Use a theme variable, a tone or light-dark().`);
}

// Markup that a script writes counts: an id in a string is an element's id.
const ids = new Set(
  [...source.matchAll(/(?<![-\w])id\s*=\s*["']?([^"'\s>]+)|\bsetAttribute\(\s*(["'])id\2\s*,\s*(["'])([^"']+)\3/gi)].map((found) => found[1] ?? found[4])
);
// The frame runs the tabs from their roles: a tab is a button that names its panel.
for (const match of markup.matchAll(/<([a-z][\w-]*)\b[^>]*\brole\s*=\s*["']?tab["'\s>][^>]*/gi)) {
  const panel = /\baria-controls\s*=\s*["']?([^"'\s>]+)/i.exec(match[0]);
  if (match[1].toLowerCase() !== "button")
    errors.push(`line ${lineOf(match.index)}: a tab is a <button type="button" role="tab">, so the keyboard reaches it.`);
  if (!panel || !ids.has(panel[1]))
    errors.push(`line ${lineOf(match.index)}: this tab shows no panel. Give it aria-controls with the id of its role="tabpanel" element.`);
}
// The rules for script code, in a script element or an event handler attribute.
function checkCode(code, start) {
  const bare = code.replace(TOKEN, (token, quote, offset) => {
    if (token[0] === "/") return blank(token);
    checkColors(token.slice(1, -1), start + offset + 1, "a script", false);
    return token[0] + blank(token.slice(1, -1)) + token[0];
  });
  for (const [pattern, message] of SCRIPT_RULES) {
    const found = pattern.exec(bare);
    if (found) errors.push(`line ${lineOf(start + found.index)}: ${message}`);
  }
  // These two read a string argument, so they match the code as written.
  for (const call of code.matchAll(/\b(?:getElementById\(\s*(["'])([^"'\\]+)\1\s*\)|addEventListener\(\s*(["'])submit\3)/g)) {
    if (bare[call.index] === " ") continue;
    const line = lineOf(start + call.index);
    if (call[2] === undefined) errors.push(`line ${line}: ${NO_FORMS}`);
    else if (!ids.has(call[2]))
      errors.push(`line ${line}: no element has the id "${call[2]}", so this lookup gives null and the script stops.`);
  }
  return bare;
}

// The offset of an attribute's value, from a match that ends at its closing quote.
const valueStart = (match, value) => match.index + match[0].length - value.length - 1;
let chartLibrary = -1;
let firstChart = -1;
let chartTheme = -1;
for (const match of source.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
  const [, attributes, code] = match;
  const start = match.index + match[0].indexOf(">") + 1;
  const src = /\bsrc\s*=\s*["']?([^"'\s>]+)/i.exec(attributes);
  if (src) {
    if (!LIBRARIES.includes(src[1]) && !MAPPED_CDN.test(src[1]))
      errors.push(`line ${lineOf(match.index)}: the script ${src[1]} does not load. Only ${LIBRARIES.join(", ")} load.`);
    else if (chartLibrary < 0 && CHART_LIBRARY.test(src[1])) chartLibrary = match.index;
    if (code.trim())
      errors.push(`line ${lineOf(match.index)}: the code inside a script that has src does not run. Close the tag with </script> and start a new <script>.`);
    continue;
  }
  if (/\btype\s*=\s*["']?application\/json/i.test(attributes)) {
    try {
      JSON.parse(code);
    } catch (cause) {
      errors.push(`line ${lineOf(start)}: the JSON data does not parse: ${cause.message}`);
    }
    continue;
  }
  if (!code.trim()) continue;
  if (!/\btype\s*=\s*["']?module/i.test(attributes)) {
    try {
      new vm.Script(code);
    } catch (cause) {
      errors.push(`line ${lineOf(start)}: the script has a syntax error: ${cause.message}`);
    }
  }
  const bare = checkCode(code, start);
  const chart = bare.search(/\bnew\s+Chart\s*\(/);
  if (chart >= 0 && firstChart < 0) firstChart = start + chart;
  const theme = bare.search(/\bapplyChartTheme\s*(?:\?\.\s*)?\(/);
  if (theme >= 0 && chartTheme < 0) chartTheme = start + theme;
}
for (const match of markup.matchAll(/\son[a-z]+\s*=\s*(["'])([\s\S]*?)\1/gi))
  checkCode(match[2], valueStart(match, match[2]));
// A chart in a function that runs after the call comes first in the text only.
if (firstChart >= 0 && (chartTheme < 0 || chartTheme > firstChart))
  (chartTheme < 0 ? errors : warnings).push(`line ${lineOf(firstChart)}: call onyx.applyChartTheme(Chart) once before the first chart, so charts take the Onyx look.`);
if (firstChart >= 0 && (chartLibrary < 0 || chartLibrary > firstChart))
  errors.push(`line ${lineOf(firstChart)}: load Chart.js with <script src="/widget-libs/chart.js"></script> before the script that uses it.`);

for (const match of source.matchAll(/<style\b[^>]*>([\s\S]*?)<\/style>/gi)) {
  const css = match[1].replace(/\/\*[\s\S]*?\*\//g, blank);
  const start = match.index + match[0].indexOf(">") + 1;
  for (const found of css.matchAll(/@import\b|url\(\s*["']?([^)"']*)/gi)) {
    if (found[1] !== undefined && /^(?:data:|#)/i.test(found[1])) continue;
    errors.push(`line ${lineOf(start + found.index)}: CSS cannot load another file (${found[0].trim()}).`);
  }
  for (const rule of css.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
    const selectors = rule[1].trim();
    checkColors(rule[2], start + rule.index + rule[1].length + 1, "a style rule", true);
    if (!selectors || selectors.startsWith("@")) continue;
    for (const selector of selectors.split(",")) {
      // The last part of a selector names the element that the rule styles.
      const last = selector.trim().split(/[\s>+~]+/).pop();
      const element = /^[a-z][a-z0-9]*/i.exec(last);
      const classes = [...last.matchAll(/\.([\w-]+)/g)].map((found) => found[1]);
      const own = classes.some((name) => !ONYX_CLASSES.has(name) && !/^tone-\d$/.test(name));
      if (own || last.includes("#")) continue;
      if ((element && BASE_ELEMENTS.has(element[0].toLowerCase())) || classes.length)
        warnings.push(`line ${lineOf(start + rule.index)}: the rule for "${selector.trim()}" changes the Onyx look of that element. Give the element your own class and style the class.`);
    }
  }
}
for (const match of markup.matchAll(/\bstyle\s*=\s*(["'])([\s\S]*?)\1/gi))
  checkColors(match[2], valueStart(match, match[2]), "a style attribute", true);

if (!/<h1\b/i.test(source)) warnings.push("The page has no <h1> that names its subject.");
if (!/<main\b/i.test(source)) warnings.push('The page has no <main class="page"> container.');

for (const message of errors) console.log(`error: ${message}`);
for (const message of warnings) console.log(`warning: ${message}`);
if (errors.length === 0)
  console.log(`ok: ${path.basename(file)} is ${(bytes / 1024).toFixed(0)} KB${warnings.length ? `, with ${warnings.length} warning(s)` : ""}.`);
process.exit(errors.length ? 1 : 0);

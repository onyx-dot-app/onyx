// The tone classes, by name: a class that only contains "tone-" defines no
// tone.
const TONES = Array.from({ length: 8 }, (_, i) => `.tone-${i + 1}`).join(", ");

// The form header's icon: a document, drawn in the text colour.
const FORM_ICON = `url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16' fill='none' stroke='black' stroke-width='1.3' stroke-linejoin='round'%3E%3Cpath d='M4 1.5h5.5L12.5 4.5v10h-8.5z'/%3E%3Cpath d='M6.5 8h4M6.5 10.5h4'/%3E%3C/svg%3E")`;

// Colour ramps by name, for compatibility with Claude models: each takes the
// nearest series colour and styles its direct children as a tone does.
const RAMPS = {
  purple: "var(--color-series-2)",
  teal: "var(--color-series-6)",
  coral: "var(--color-series-8)",
  pink: "var(--color-series-7)",
  gray: "color-mix(in srgb, var(--color-text) 50%, var(--color-background))",
  blue: "var(--color-series-1)",
  green: "var(--color-series-3)",
  amber: "var(--color-series-4)",
  red: "var(--color-series-5)",
};
const RAMP_CLASSES = Object.keys(RAMPS)
  .map((name) => `.c-${name}`)
  .join(", ");

/**
 * Default SVG presentation properties, one rule per property. Each rule
 * applies only to elements without that attribute: any CSS rule beats a
 * presentation attribute, so this keeps a model's `fill="…"` or D3's
 * `.attr("fill", …)` in force.
 */
function svgDefaults(
  selectors: string[],
  declarations: Record<string, string>
): string {
  return Object.entries(declarations)
    .map(
      ([property, value]) =>
        `:where(${selectors.map((selector) => `${selector}:not([${property}])`).join(", ")}) { ${property}: ${value}; }`
    )
    .join("\n");
}

/**
 * The frame's base styles, under the visual's own: every rule for the
 * visual's elements is in `:where()`, which adds no specificity. Plain HTML
 * then reads as Onyx, and the helper classes that the guidance teaches give
 * cards, stat tiles, charts, slider rows, option tiles, tones and diagram
 * nodes and edges. Code that is one `<svg>` root element is an SVG drawing:
 * it fills the width. The `onyx-` rules style what the frame adds itself.
 */
export const BASE_STYLE = `
:root[data-mode="dark"] {
  --surface-2: color-mix(in srgb, var(--color-text) 6%, var(--color-background));
  --slider-thumb: #d4d4d4;
}
:root {
  --slider-thumb: #ffffff;
  --surface-0: color-mix(in srgb, var(--color-text) 4%, var(--color-background));
  --surface-1: var(--color-background);
  --surface-2: #ffffff;
  --bg-neutral: var(--color-surface);
  --bg-accent: color-mix(in srgb, var(--color-accent) 14%, transparent);
  --bg-danger: color-mix(in srgb, var(--color-negative) 14%, transparent);
  --bg-success: color-mix(in srgb, var(--color-positive) 14%, transparent);
  --bg-warning: color-mix(in srgb, var(--color-warning) 14%, transparent);
  --text-primary: var(--color-text);
  --text-secondary: var(--color-text-muted);
  --text-muted: color-mix(in srgb, var(--color-text-muted) 80%, transparent);
  --text-accent: var(--color-accent);
  --text-danger: var(--color-negative);
  --text-success: var(--color-positive);
  --text-warning: var(--color-warning);
  --border: var(--color-border);
  --border-strong: var(--color-series-muted);
  --border-stronger: color-mix(in srgb, var(--color-text) 35%, transparent);
  --border-accent: color-mix(in srgb, var(--color-accent) 45%, transparent);
  --border-danger: color-mix(in srgb, var(--color-negative) 45%, transparent);
  --border-success: color-mix(in srgb, var(--color-positive) 45%, transparent);
  --border-warning: color-mix(in srgb, var(--color-warning) 45%, transparent);
  --pad-sm: 8px; --pad-md: 12px; --pad-lg: 16px; --pad-xl: 24px;
  --gap-xs: 4px; --gap-sm: 8px; --gap-md: 12px; --gap-lg: 16px; --gap-xl: 24px;
  --fill-accent: var(--color-accent);
  --fill-ghost-hover: color-mix(in srgb, var(--color-text) 6%, transparent);
  --p: var(--text-primary);
  --s: color-mix(in srgb, var(--color-text-muted) 55%, var(--color-text));
  --t: var(--text-muted);
  --bg2: var(--bg-neutral);
  --b: var(--border);
}
html, body { margin: 0; padding: 0; background: transparent; }
html { overflow: auto hidden; }
[hidden] { display: none !important; }
/* Reduced motion, from the OS or the app: no transitions or animations. */
:root[data-motion="reduced"] :where(*, ::before, ::after) { transition-duration: 0s !important; animation-duration: 0s !important; animation-iteration-count: 1 !important; }
body { display: flow-root; color: var(--color-text); font: 400 14px/1.5 var(--font-sans); overflow-wrap: break-word; -webkit-font-smoothing: antialiased; }
:where(*, ::before, ::after) { box-sizing: border-box; }
:where(body > svg:only-child) { display: block; width: 100%; height: auto; }
:where(h1, h2, h3, h4) { margin: 0 0 8px; font-weight: 500; line-height: 1.3; }
:where(h1) { font-size: 20px; } :where(h2) { font-size: 17px; } :where(h3) { font-size: 15px; } :where(h4) { font-size: 14px; }
:where(h3 + .label) { margin-top: -4px; }
:where(p) { margin: 0 0 8px; }
:where(small, .label) { font-size: 13px; color: var(--color-text-muted); }
:where(.card) { position: relative; border: 1px solid var(--color-border); border-radius: var(--radius); padding: 16px 20px; }
:where(.card:has(> .question)) { overflow: hidden; }
:where(.grid) { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }
:where(.tile) { display: flex; flex-direction: column; gap: 4px; background: var(--color-surface); border-radius: 10px; padding: 14px 16px; }
:where(.stat) { font-size: 26px; font-weight: 500; letter-spacing: -0.01em; line-height: 1.2; font-variant-numeric: tabular-nums; }
:where(.chart) { position: relative; height: 260px; margin-top: 16px; }
:where(.slider-row) { display: grid; grid-template-columns: minmax(96px, 140px) 1fr 132px; align-items: center; gap: 16px; min-height: 36px; }
:where(.slider-row > :first-child) { color: var(--color-text-muted); }
:where(.slider-row > :last-child) { text-align: end; font-weight: 500; font-variant-numeric: tabular-nums; }
:where(.tone-1) { --tone: var(--color-series-1); } :where(.tone-2) { --tone: var(--color-series-2); }
:where(.tone-3) { --tone: var(--color-series-3); } :where(.tone-4) { --tone: var(--color-series-4); }
:where(.tone-5) { --tone: var(--color-series-5); } :where(.tone-6) { --tone: var(--color-series-6); }
:where(.tone-7) { --tone: var(--color-series-7); } :where(.tone-8) { --tone: var(--color-series-8); }
:where(${TONES}, ${RAMP_CLASSES}) { --tone-fill: color-mix(in srgb, var(--tone) 13%, var(--color-background)); --tone-line: color-mix(in srgb, var(--tone) 55%, var(--color-background)); --tone-text: color-mix(in srgb, var(--tone) 60%, var(--color-text)); }
${svgDefaults(["svg text"], { fill: "currentColor" })}
:where(svg [font-family="sans-serif"]) { font-family: var(--font-sans); }
${svgDefaults(["svg .tick text"], { "font-size": "11px" })}
${svgDefaults([".swatch ~ text"], { "font-size": "13px", fill: "var(--color-text-muted)" })}
:where(.swatch) { display: inline-block; width: 10px; height: 10px; border-radius: 3px; background: var(--tone, var(--color-text-muted)); }
${svgDefaults(["svg .swatch"], { fill: "var(--tone-fill, var(--color-background))", stroke: "var(--tone-line, var(--color-series-muted))", rx: "3px" })}
${svgDefaults([".node > rect"], { fill: "var(--color-background)", stroke: "var(--color-series-muted)", "stroke-width": "1px", rx: "10px" })}
${svgDefaults([".node > text"], { "text-anchor": "middle", "dominant-baseline": "central", "font-size": "14px", "font-weight": "500", fill: "var(--color-text)" })}
${svgDefaults([".node > text ~ text"], { "font-size": "12px", "font-weight": "400", fill: "var(--color-text-muted)" })}
${svgDefaults([`.node:is(${TONES}) > rect`], { fill: "var(--tone-fill)", stroke: "var(--tone-line)" })}
${svgDefaults([`.node:is(${TONES}) > text`], { fill: "var(--tone-text)" })}
${svgDefaults([`.node:is(${TONES}) > text ~ text`], { fill: "color-mix(in srgb, var(--tone) 80%, var(--color-text))" })}
${svgDefaults([".edge"], { fill: "none", stroke: "color-mix(in srgb, var(--color-text) 45%, var(--color-background))", "stroke-width": "1.25px", "marker-end": "url(#onyx-arrow)" })}
${svgDefaults([".edge.dashed"], { "stroke-dasharray": "4 4" })}
${svgDefaults([".edge-label"], { "font-size": "12px", fill: "var(--color-text-muted)", "paint-order": "stroke", stroke: "var(--onyx-halo, var(--color-background))", "stroke-width": "6px", "stroke-linejoin": "round" })}
svg text.onyx-label { paint-order: stroke; stroke: var(--onyx-halo, var(--color-background)); stroke-width: 6px; stroke-linejoin: round; }
${Object.entries(RAMPS)
  .map(([name, colour]) => `:where(.c-${name}) { --tone: ${colour}; }`)
  .join("\n")}
${svgDefaults(["svg .t"], { "font-size": "14px", "font-weight": "400", fill: "var(--color-text)" })}
${svgDefaults(["svg .ts"], { "font-size": "12px", "font-weight": "400", fill: "var(--color-text-muted)" })}
${svgDefaults(["svg .th"], { "font-size": "14px", "font-weight": "500", fill: "var(--color-text)" })}
${svgDefaults(["svg .box"], { fill: "var(--color-background)", stroke: "var(--color-series-muted)" })}
${svgDefaults(["svg .arr"], { fill: "none", stroke: "color-mix(in srgb, var(--color-text) 45%, var(--color-background))", "stroke-width": "1.5px", "marker-end": "url(#onyx-arrow)" })}
${svgDefaults(["svg .leader"], { fill: "none", stroke: "var(--color-text-muted)", "stroke-width": "0.5px", "stroke-dasharray": "3 3" })}
${svgDefaults([`:where(${RAMP_CLASSES}) > :where(rect, circle, ellipse, polygon)`, `:where(rect, circle, ellipse, polygon):where(${RAMP_CLASSES})`], { fill: "var(--tone-fill)", stroke: "var(--tone-line)" })}
${svgDefaults([`:where(${RAMP_CLASSES}) > text`], { fill: "var(--tone-text)" })}
${svgDefaults([`:where(${RAMP_CLASSES}) > :where(text.ts, text ~ text)`], { fill: "color-mix(in srgb, var(--tone) 80%, var(--color-text))" })}
:where(svg .node[onclick]) { cursor: pointer; transition: opacity 0.15s; }
:where(svg .node[onclick]:hover) { opacity: 0.8; }
:where(svg [onclick]:focus-visible) { outline: 2px solid var(--color-accent); outline-offset: 2px; }
:where(.elicit) { display: block; margin: 0; border: 1px solid var(--color-border); border-radius: var(--radius); overflow: hidden; }
:where(.elicit-header) { display: flex; align-items: center; gap: 8px; padding: 16px 20px 4px; font-weight: 500; }
:where(.elicit-header[data-icon])::before { content: ""; width: 16px; height: 16px; flex: none; background: currentColor; -webkit-mask: ${FORM_ICON} center / contain no-repeat; mask: ${FORM_ICON} center / contain no-repeat; }
:where(.elicit-group) { display: grid; gap: 10px; padding: 16px 20px; }
:where(.elicit-group + .elicit-group) { border-top: 1px solid var(--color-border); }
:where(.elicit-question) { display: block; font-weight: 400; }
:where(.elicit-pills) { display: flex; flex-wrap: wrap; gap: 8px; }
:where(.elicit-pill) { font-weight: 400; border-radius: 10px; padding: 8px 14px; }
:where(.elicit-pill[aria-pressed="true"]) { border-color: var(--color-accent); box-shadow: inset 0 0 0 1px var(--color-accent); }
:where(.elicit-other, .elicit-textarea) { width: 100%; }
:where(.elicit-footer) { display: flex; justify-content: space-between; align-items: center; padding: 10px 16px; border-top: 1px solid var(--color-border); }
:where(.elicit-skip) { border-color: transparent; color: var(--color-text-muted); }
:where(.elicit-submit) { color: var(--color-background); background: var(--color-text); border-color: transparent; }
:where(.elicit-submit:hover) { background: var(--color-text); opacity: 0.85; }
#onyx-arrow path { stroke: color-mix(in srgb, var(--color-text) 45%, var(--color-background)); stroke: context-stroke; }
:where(button) { font: inherit; font-weight: 500; color: var(--color-text); background: transparent; border: 1px solid var(--color-border); border-radius: 8px; padding: 6px 14px; cursor: pointer; transition: background-color 0.15s, opacity 0.15s; }
:where(button:hover) { background: var(--color-surface); }
:where(button.primary, button[type="submit"]) { color: var(--color-background); background: var(--color-text); border-color: transparent; }
:where(button.primary:hover, button[type="submit"]:hover) { background: var(--color-text); opacity: 0.85; }
:where(button.quiet) { border-color: transparent; color: var(--color-text-muted); }
:where(button:disabled) { opacity: 0.5; cursor: default; }
:where(input:not([type]), input[type="text"], input[type="number"], input[type="email"], input[type="search"], input[type="date"], input[type="time"], input[type="month"], select, textarea) { font: inherit; color: var(--color-text); background-color: var(--color-surface); border: 1px solid var(--color-border); border-radius: 8px; padding: 6px 10px; min-height: 34px; box-sizing: border-box; }
:where(select) { appearance: none; padding-right: 30px; background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' fill='none' stroke='%23888' stroke-width='1.5'%3E%3Cpath d='M3 4.5l3 3 3-3'/%3E%3C/svg%3E"); background-repeat: no-repeat; background-position: right 10px center; }
:where(select option) { color: var(--color-text); background: var(--color-background); }
:where(input, select, textarea, button):focus-visible { outline: 2px solid var(--color-accent); outline-offset: 1px; }
:where(input[type="checkbox"], input[type="radio"]) { accent-color: var(--color-accent); }
:where(label) { color: var(--color-text); }
:where(input[type="range"]) { --onyx-range-track: color-mix(in srgb, var(--color-text) 12%, transparent); appearance: none; -webkit-appearance: none; width: 100%; height: 24px; margin: 0; background: transparent; cursor: pointer; }
:where(input[type="range"])::-webkit-slider-runnable-track { height: 4px; border-radius: 2px; background: var(--onyx-range-track); }
:where(input[type="range"])::-webkit-slider-thumb { -webkit-appearance: none; width: 18px; height: 18px; margin-top: -7px; border-radius: 50%; background: var(--slider-thumb); border: 1px solid color-mix(in srgb, var(--color-text) 24%, transparent); box-shadow: 0 1px 2px rgb(0 0 0 / 0.12); box-sizing: border-box; transition: box-shadow 0.15s; }
:where(input[type="range"]:hover)::-webkit-slider-thumb { box-shadow: 0 1px 2px rgb(0 0 0 / 0.12), 0 0 0 4px color-mix(in srgb, var(--color-text) 8%, transparent); }
:where(input[type="range"])::-moz-range-track { height: 4px; border-radius: 2px; background: var(--onyx-range-track); }
:where(input[type="range"])::-moz-range-thumb { width: 16px; height: 16px; border-radius: 50%; background: var(--slider-thumb); border: 1px solid color-mix(in srgb, var(--color-text) 24%, transparent); box-shadow: 0 1px 2px rgb(0 0 0 / 0.12); }
:where(input[type="range"]:hover)::-moz-range-thumb { box-shadow: 0 1px 2px rgb(0 0 0 / 0.12), 0 0 0 4px color-mix(in srgb, var(--color-text) 8%, transparent); }
:where(.question) { display: grid; gap: 10px; padding: 16px 20px; }
:where(.question + .question) { border-top: 1px solid var(--color-border); }
/* In a card, sections and the button row span its full width, past the
   card's padding, which still insets everything else: a header, a note or
   loose text. */
:where(.card > .question, .card > .actions) { margin-inline: -20px; }
:where(.card > .question:first-child) { padding-top: 0; }
:where(.card > .question:last-child) { padding-bottom: 0; }
:where(.card > .actions:last-child) { margin-bottom: -16px; }
:where(.card > :not(.question):has(+ .question)) { margin-bottom: 16px; }
:where(.card > :not(.question) + .question) { border-top: 1px solid var(--color-border); }
:where(.question > h4) { margin: 0; font-weight: 400; }
:where(.options) { display: flex; flex-wrap: wrap; gap: 8px; }
:where(.option) { position: relative; display: flex; align-items: center; gap: 12px; padding: 12px 16px; border: 1px solid var(--color-border); border-radius: 10px; cursor: pointer; transition: border-color 0.15s; }
:where(.option:not(:has(strong))) { flex-direction: column; justify-content: center; gap: 8px; min-width: 96px; padding: 16px; font-weight: 500; }
:where(.option:hover) { border-color: color-mix(in srgb, var(--color-text) 30%, transparent); }
:where(.option:has(input:checked)) { border-color: var(--color-accent); box-shadow: inset 0 0 0 1px var(--color-accent); }
:where(button[aria-pressed="true"]) { border-color: var(--color-accent); box-shadow: inset 0 0 0 1px var(--color-accent); }
:where(.option:has(input:focus-visible)) { outline: 2px solid var(--color-accent); outline-offset: 1px; }
:where(.option > input) { position: absolute; opacity: 0; pointer-events: none; }
:where(.option svg) { width: 32px; height: 32px; flex: none; }
:where(.option strong) { display: block; font-weight: 500; }
:where(.option small) { display: block; }
:where(.actions) { display: flex; justify-content: space-between; align-items: center; padding: 10px 16px; border-top: 1px solid var(--color-border); }
:where(table) { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
:where(th) { font-size: 13px; font-weight: 500; color: var(--color-text-muted); text-align: start; }
:where(th, td) { padding: 8px 12px; border-bottom: 1px solid var(--color-border); }
:where(code) { font-family: var(--font-mono); font-size: 13px; }
.onyx-view-toggle { position: absolute; top: 12px; inset-inline-end: 16px; z-index: 1; display: flex; gap: 2px; padding: 2px; border-radius: 8px; background: var(--color-surface); }
.onyx-view-toggle button { display: grid; place-items: center; width: 28px; height: 24px; padding: 0; border: 0; border-radius: 6px; color: var(--color-text-muted); background: transparent; }
.onyx-view-toggle button[aria-pressed="true"] { color: var(--color-text); background: var(--color-background); box-shadow: 0 0 0 1px var(--color-border); }
.onyx-chart-table { position: absolute; top: 0; inset-inline: 0; overflow: auto; background: var(--color-background); }
/* The table view takes its rows' height, up to a limit, instead of the
   chart's; the chart and its legend hide. */
.onyx-table-view { height: auto !important; }
.onyx-table-view > canvas { display: none !important; }
.onyx-table-view > .onyx-chart-table { position: static; max-height: 480px; }
/* A table wider than its column scrolls sideways on its own. */
table.onyx-wide { display: block; overflow-x: auto; }
table.onyx-wide :is(th, td) { white-space: nowrap; }
/* A drawing that keeps its readable size in a narrow column scrolls
   sideways. */
:where(body:has(> svg.onyx-scrolls)) { overflow-x: auto; }
/* In a narrow column, a slider row puts the track under its label and
   value, at the full width. */
@media (max-width: 480px) {
  :where(.slider-row) { grid-template-columns: 1fr auto; row-gap: 4px; }
  :where(.slider-row > :nth-child(2)) { grid-column: 1 / -1; grid-row: 2; }
}
@media (max-width: 400px) {
  :where(.card) { padding: 16px; }
  :where(.card > .question, .card > .actions) { margin-inline: -16px; }
}
.onyx-chart-table th, .onyx-chart-table td { padding: 8px 0; }
.onyx-chart-table :is(th, td) + :is(th, td) { text-align: end; }
`;

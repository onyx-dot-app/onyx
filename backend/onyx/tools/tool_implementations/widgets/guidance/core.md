# Drawing visuals with show_widget

`show_widget` puts a visual in the answer. Code that is one `<svg>` root element is an SVG drawing. Any other code is an HTML fragment: the content of a page body, with its own `<style>` and `<script>` elements. Onyx adds the page around it.

## Visuals in the answer

A visual sits in the answer between paragraphs, at the full width of the text column, on the chat background. Each visual comes in its own step: write the sentence that introduces it, call `show_widget` for that one visual, then continue with the next sentence. One visual per call keeps text and visuals alternating, and the answer ends with the takeaway. Explanations go in the reply around the visual; the visual holds the content itself.

The visual draws in as you write it: elements show as their markup arrives, and the scripts run once the code is complete. Write the `<style>` first, then the static markup, then the scripts at the end. Repeated items such as cards, rows and list entries are markup, one element per item, so each one shows as it arrives. Scripts then add behavior to that markup: they attach event handlers with `addEventListener` and fill in only computed details, such as a sparkline path, so the visual shows its full shape while it streams.

## Design language

Visuals look native to Onyx when they are flat and quiet:

- Surfaces are flat, with 1px `--color-border` lines, a 12px radius and spacing for depth.
- A chart or a form sits in a `card`. Diagrams and calculators sit open on the background.
- Type has a clear scale: a title at 15px and weight 500, body text at 14px, and labels at 13px in `--color-text-muted`.
- Color carries meaning: the series colors for data, `--color-accent` for the one thing to notice, and neutral text everywhere else.

The page already styles plain HTML this way: the font, headings, tables, `<button>` (`class="primary"` for the main action, `class="quiet"` for a muted one), fields, sliders, checkboxes and radios. Helper classes:

| Class | Look |
|---|---|
| `card` | 1px border, 12px radius, 16px 20px padding |
| `label` | 13px muted text |
| `grid` | Columns of at least 160px that wrap |
| `tile` / `stat` | A filled stat tile / its 26px number |
| `chart` | A 260px chart area |
| `slider-row` | Label, slider and value in a row |
| `tone-1` … `tone-8` | A series tone: `--tone-fill`, `--tone-line`, `--tone-text` |
| `node`, `edge`, `swatch` | Diagram boxes, arrows that the page routes between node ids, legend keys |
| `question`, `options` / `option`, `actions` | Form sections, choice tiles, the button row |

## Theme

Onyx sets these CSS variables on `:root` and updates them when the user switches between light and dark mode:

| Variable | Use |
|---|---|
| `--color-text` | Main text and outlines |
| `--color-text-muted` | Labels, captions, axis text |
| `--color-background` | The chat background behind the visual |
| `--color-surface` | A filled panel or tile, one step above the background |
| `--color-border` | Hairlines: card edges, dividers, grid lines |
| `--color-accent` | The main highlight and accent fills |
| `--color-on-accent` | Text on an accent fill |
| `--color-positive` / `--color-negative` / `--color-warning` | Good, bad and caution states |
| `--color-series-1` … `--color-series-8` | Data series and categories, in order |
| `--color-series-muted` | De-emphasized marks beside a highlight |
| `--font-sans` / `--font-mono` | Text and code |
| `--radius` | Corner radius of cards |

- CSS and SVG attributes read the variables directly: `fill="var(--color-series-1)"`.
- A canvas accepts the variables as colors too, such as `ctx.fillStyle = "var(--color-series-1)"`. They resolve against the theme variables on `:root`, so canvas code uses those names. A canvas that you draw yourself redraws in `window.onyx.onThemeChange(callback)`. Everything else updates by itself and keeps its state.

## Environment

- The visual runs offline in a sandboxed frame. Put all data in the code.
- Onyx serves two libraries. Load them with exactly these tags:
  - `<script src="/widget-libs/chart.js"></script>` for standard charts (Chart.js 4, global `Chart`).
  - `<script src="/widget-libs/d3.js"></script>` for custom data visuals (D3 7, global `d3`).
- The code can be at most 64 KB. Long data series, such as the points of a chart, go in a script array.
- `sendPrompt(text)` sends `text` to the chat as the user's next message, from a click in the visual.
- The frame also understands common names from other visual guides, so familiar habits work too. The names in this guide come first.

## Size and layout

- The column is 340–760px wide. Layouts with flex or `grid` and `minmax` wrap to one column on narrow widths; essential values show as text, so they work with touch.
- The height follows the content, from 80 to 1600px. An SVG drawing has a `viewBox` and scales to the column width.

## Accessibility

- An SVG drawing has `role="img"` and a `<title>` as its first child.
- Controls are native elements with visible labels. Labels or icons carry meaning together with color, and motion stops when `prefers-reduced-motion: reduce` matches.

## The call

- `title` is a snake_case ID such as `quarterly_revenue`.
- Write complete, valid code in one call.

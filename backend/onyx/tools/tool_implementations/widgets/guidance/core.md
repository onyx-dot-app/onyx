# Drawing visuals with show_widget

`show_widget` puts a visual in the answer. Code that is one `<svg>` root element is an SVG drawing. Any other code is an HTML fragment: the content of a page body, with its own `<style>` and `<script>` elements. Onyx adds the page around it.

## Visuals in the answer

A visual sits in the answer between paragraphs, at the full width of the text column, on the chat background. Write a short sentence that introduces the visual, then call `show_widget`, then give the takeaway in a sentence or two. Each visual in an answer gets its own introduction, so text and visuals alternate.

The visual draws in as you write it: elements show as their markup arrives, and the scripts run once the code is complete. Write the `<style>` first, then the markup, then the scripts at the end. Attach event handlers in the scripts with `addEventListener`, so every control works once the code is complete.

## Design language

Visuals look native to Onyx when they are flat and quiet:

- Surfaces are flat. Group content with 1px `--color-border` lines and the `--radius` corner (12px), or leave it open on the background. Depth comes from spacing and type alone.
- Padding is 16–20px inside a card, with generous gaps (12–24px) between parts.
- Type has a clear scale: a title at 15–16px in the interface font at weight 500, body text at 14px, and labels at 13px in `--color-text-muted`. Big numbers are 24px at weight 500.
- Color carries meaning: the series colors for data, `--color-accent` for the one thing to notice, and neutral text everywhere else.

The page already styles plain HTML this way: the font, headings, paragraphs, tables, `<button>` (add `class="primary"` for the main action), text, number, date and select fields, sliders, checkboxes and radios. Helper classes:

| Class | Look |
|---|---|
| `card` | 1px border, 12px radius, 16px 20px padding |
| `label` | 13px muted text |
| `stat` | 24px number at weight 500 |
| `grid` | Columns of at least 160px that wrap |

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
| `--font-sans` / `--font-mono` | Text and code |
| `--radius` | Corner radius of cards |

- CSS and SVG attributes read the variables directly: `fill="var(--color-series-1)"`.
- `window.onyx.theme.mode` is `"light"` or `"dark"`. `window.onyx.onThemeChange(callback)` runs after the variables change, so code that copied colors into JavaScript can redraw. Everything else updates by itself and keeps its state.

## Environment

- The visual runs in a sandboxed frame that works offline. Put all data in the code. Images are inline SVG, `data:` URLs or canvas drawings.
- Onyx serves two libraries. Load them with exactly these tags:
  - `<script src="/widget-libs/chart.js"></script>` for standard charts (Chart.js 4, global `Chart`).
  - `<script src="/widget-libs/d3.js"></script>` for custom data visuals (D3 7, global `d3`).
- Plain HTML, CSS and SVG load fastest; a library is worth it when it saves real work.
- The code can be at most 64 KB. Generate repeated parts in a script loop.

## Size and layout

- The column is 340–760px wide, from a phone to a desktop. Lay out with flex or `grid` and `minmax`, so content wraps to one column on narrow widths, and show essential values as text so they work with touch.
- The height follows the content, from 80 to 1600px.
- An SVG drawing has a `viewBox` and scales to the column width.
- A canvas sits in a container with a fixed height, such as `height: 280px`.

## Accessibility

- An SVG drawing has `role="img"` and a `<title>` as its first child.
- Controls are native elements with visible labels. Labels or icons carry meaning together with color.
- Motion is short and stops when `prefers-reduced-motion: reduce` matches.

## The call

- `title` is a snake_case ID such as `quarterly_revenue`.
- Write complete, valid code in one call.

# Drawing visuals with show_widget

`show_widget` puts a visual in the chat. Code that starts with `<svg` is an SVG image. Any other code is an HTML fragment: the content of a page body, with its own `<style>` and `<script>` elements. Onyx adds the page around it.

## Environment

- The visual runs in a sandboxed frame that is self-contained and works offline. Put all data in the code. Images are inline SVG, `data:` URLs or canvas drawings.
- Inline scripts run. State lives in JavaScript variables for the life of the visual.
- Onyx serves two libraries. Load them with exactly these tags:
  - `<script src="/widget-libs/chart.js"></script>` for standard charts (Chart.js 4, global `Chart`).
  - `<script src="/widget-libs/d3.js"></script>` for custom data visuals (D3 7, global `d3`).
- Plain SVG, HTML, CSS and JavaScript come first. They load fastest and follow the theme with no code. Use a library when it saves real work.
- The code can be at most 64 KB. Generate repeated parts (grid lines, rows, many points) in a script loop.

## Theme

Onyx sets these CSS variables on `:root` and changes them when the user switches between light and dark mode. Use them for every color and font, so the visual matches Onyx in both modes:

| Variable | Use |
|---|---|
| `--color-text` | Main text, axis labels, strokes of outlines |
| `--color-text-muted` | Secondary text, captions, grid lines |
| `--color-background` | The chat background, for knockouts and halos |
| `--color-surface` | Cards, panels, tooltips, input fields |
| `--color-border` | Borders and dividers |
| `--color-accent` | The main highlight, links, primary buttons |
| `--color-positive` / `--color-negative` / `--color-warning` | Good, bad and caution states |
| `--color-series-1` … `--color-series-8` | Data series, in order |
| `--font-sans` / `--font-mono` | Text and code |
| `--radius` | Corner radius of cards and controls |

- The frame background is transparent, so the chat background shows through, and a visual without an outer background color blends into the chat.
- CSS and SVG attributes read the variables directly: `fill="var(--color-series-1)"`, `color: var(--color-text)`.
- Script code reads a value with `getComputedStyle(document.documentElement).getPropertyValue("--color-text").trim()`.
- `window.onyx.theme.mode` is `"light"` or `"dark"`. `window.onyx.onThemeChange(callback)` calls `callback` after the variables change. Code that copied colors into JavaScript (a canvas, a Chart.js chart) reads them again and redraws in that callback. Everything else updates by itself and keeps its state.

## Size and layout

- The visual fills the width of the chat column. Its height follows its content, from 80 to 1600 px; taller content scrolls inside the visual.
- Design for the column width of the platform below. Use relative widths (`width: 100%`, flex, grid) so the visual fits any width.
- For SVG, set `viewBox` and `width="100%"`, and leave out a fixed `height`. The image scales to the column and keeps its proportions.
- Give canvas-based charts a container with a fixed height, such as `height: 320px`.
- Use 14 px for body text and at least 12 px for labels. Leave 8–16 px of padding at the edges.

## Accessibility

- An SVG image has `role="img"` and a `<title>` as its first child that says what it shows.
- Each control has a visible label. Controls are native elements (`<button>`, `<input>`, `<select>`), so they work with the keyboard.
- Text uses `--color-text` or `--color-text-muted` on the background, which gives enough contrast in both modes.
- Color is never the only signal: add labels, patterns or icons to series and states.
- Motion is short and stops when `prefers-reduced-motion: reduce` matches.

## Writing the call

- `title` is a snake_case ID such as `quarterly_revenue`. It is also the download file name.
- Write complete, valid code in one call. A visual that fails shows its source to the user.
- After the call, tell the user in one or two sentences what the visual shows. The user sees it, so there is no need to describe its code.

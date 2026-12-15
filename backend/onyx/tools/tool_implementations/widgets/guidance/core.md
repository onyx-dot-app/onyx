# Drawing visuals with show_widget

`show_widget` puts one visual in the answer: a diagram, a chart, a small tool, a form or a picture. Onyx draws it in a sandboxed frame between the paragraphs of your reply, at the full width of the text column, on the chat background.

## The call

- `widget_code` that is one `<svg>` root element is an SVG drawing. It fills the column width and scales with it.
- Any other code is an HTML fragment: the content of a page body, with its own `<style>` and `<script>` elements. Onyx supplies the page around it: the doctype, the head, the fonts, the theme and the base styles. Start the code with your first content element.
- `title` is a snake_case ID that starts with a letter and has at most 64 characters. Make it specific: `checkout_request_flow`, `q3_revenue_by_region`.
- The code is at most 64 KB.
- **Content is markup:** every card, row, tile, node, option, label and value the reader reads. A script draws geometry without text of its own: pattern cells, particles, marks, sparkline paths. For a layout algorithm (treemap, force), write the title, label line and data first.
- **Plan before the first tag.** List the parts, their rows and columns, and compute their positions and sizes. Every element that you stream is final: the reader watches it arrive. To change the layout, call `show_widget` again with a new title.
- Write code without comments.

## Visuals in the answer

For one visual:

1. Write the sentence that introduces the visual.
2. Call `show_widget`.
3. Continue the reply: what the visual shows, and the takeaway.

When the reply has several visuals, one sentence may introduce them; write about each after the calls. Promise only the visuals that you draw: when the reply says "two diagrams", it has two calls. For a complex subject, several small visuals read better than one dense one.

When a visual that you drew has a problem (a wrong value, an overlap, a script error), call `show_widget` again with the complete corrected code and a new specific title, such as `checkout_flow_with_retries`. Say in one short sentence that the new version replaces the one above.

The visual itself is:

- **Native.** The visual looks like part of Onyx: the interface font, the theme colors, 1px hairlines and the 12px radius. A reader sees one answer.
- **Flat.** Solid fills, hairline borders and spacing give structure. Depth comes from a surface one step above the background.
- **Compact.** The visual shows the essential parts at a glance. Detail goes in the reply, or one click away through `sendPrompt`.
- **Text in the reply, visual in the tool.** Introductions, explanations, caveats and the takeaway go in your reply text around the call. The visual holds only the visual: shapes, labels, values and controls. A heading inside a visual is a card title, a form question or a part of a mockup.

## Helper classes

Bare tags plus these classes give the Onyx look. A typical HTML visual:

```
<div class="card">
  <h3>Title in sentence case</h3>
  <div class="label">Unit and scope</div>
  <div class="grid">
    <div class="tile"><span class="label">Metric</span><span class="stat">42%</span></div>
    <div class="tile"><span class="label">Metric</span><span class="stat">1.2M</span></div>
  </div>
  <p style="margin-top: 16px"><button type="button" class="primary">Main action</button> <button type="button" class="quiet">Muted action</button></p>
</div>
```

The page styles plain HTML as Onyx: the font, headings, paragraphs, tables, `code`, buttons, text fields, selects, sliders, checkboxes and radios. Write bare tags and add only what differs.

| Class | Look |
|---|---|
| `card` | 1px border, 12px radius, 16px 20px padding; a bounded object, a chart or a form |
| `label` | 13px muted text; a caption, a unit line, a metric name |
| `grid` | Columns of at least 160px with 12px gaps that wrap |
| `tile` | A filled stat tile on the surface color, with 4px gaps between its lines |
| `stat` | The 26px number of a tile |
| `chart` | A 260px chart area that holds a canvas |
| `slider-row` | Muted label, slider and right-aligned value in one row |
| `primary` / `quiet` | On a button: the main action, filled in the text color / a muted action without a border |
| `tone-1` … `tone-8` | A series tone that sets `--tone-fill`, `--tone-line` and `--tone-text` |
| `swatch` | A 10px legend key in its tone color |
| `question`, `options`, `option`, `actions` | Form sections, a row of choice tiles, one choice tile, the button row |
| `node`, `edge`, `edge-label` | Diagram boxes, arrows that the page routes between node IDs, the labels of edges |
| `t`, `ts`, `th`, `box`, `arr`, `leader` | SVG text at 14px, 12px muted and 14px medium; a neutral box; an arrow line; a dashed leader line |

A tone works in HTML and SVG. `class="tone-3"` on an element gives it and its children `--tone` (the series color), `--tone-fill` (a soft fill), `--tone-line` (a 1px line) and `--tone-text` (text on the fill). Write `background: var(--tone-fill); color: var(--tone-text)` for a colored badge. Tones read in both modes.

| You need | Use |
|---|---|
| A bounded panel | `card` |
| A caption, unit line or metric name | `label` |
| Headline numbers | `grid` of `tile`, each with `label` and `stat` |
| A chart | `card` with `h3`, `label` and a `chart` area |
| A slider with its value | `slider-row` |
| The main and the muted action | `button.primary`, `button.quiet` |
| A colored badge, avatar or area | `tone-N` with `--tone-fill` and `--tone-text` |
| A legend key | `swatch` in a `tone-N` |
| A form | `card` of `question` sections, `options` of `option` tiles, `actions` |

**Why custom styles break the look.** Every base rule has the lowest priority, so any rule of yours wins. A rule for `button`, `.card`, `table` or `input` replaces the Onyx look of those elements. Style your own class names, and use the classes above for the parts that they cover.

## Streaming

The frame shows the code while you write it:

- Elements appear as their markup arrives, with a short fade. A tag that is not complete yet waits.
- Scripts run once, after the code is complete, in document order. A `<script src>` loads before the next script runs.
- Inline `on…` attributes start to work when the code is complete.
- In SVG, an edge between named nodes appears when both nodes exist.

Write the code in this order:

1. **`<style>`, short.** Only the rules that the base styles do not give. About 20 rules or fewer.
2. **Static markup.** Every card, row, tile, node, option, label and value as its own element, with its final text. The visual then has its full shape while it streams.
3. **`<script>` last.** Library tags first, then your code. Scripts attach handlers, draw geometry and set up steppers.

While the visual streams, native controls already respond: radios, checkboxes, sliders, selects and `<details>`. CSS state such as `:checked` and `:has()` works too. Script behavior starts when the code is complete.

Content that a script reveals later is invisible while the visual streams, so write content as visible markup. A stepper script hides the extra panels after the code completes. The one exception is state panels in a mockup (the other tabs, a closed menu): they may start with the `hidden` attribute.

## Layout and size

- **Width.** The column is about 680–760px wide on a desktop and down to about 340px on a phone. Lay out with flex or CSS grid, with `minmax(0, 1fr)` columns, so the layout wraps on narrow screens.
- **SVG attributes.** Attributes that you set on SVG elements (`fill`, `stroke`, `rx`, font size and weight, `text-anchor`, markers) win over the frame's defaults. Plain shapes and text without them keep the Onyx look.
- **SVG width.** A `viewBox` 680 units wide draws at about 1:1 in the column, so its font sizes are real sizes. A diagram (nodes and edges) keeps the width of its view; the frame trims only empty bands at the top and bottom. Every other SVG keeps its own `viewBox`: set it to the extent of the drawing.
- **Height.** The frame grows to the content: from 80 to 1600px. Past 1600px the frame scrolls, so keep each visual shorter and split a long one into two.
- **Flow.** The frame measures the body, which contains its floats. Elements in the flow and floats add height; fixed and absolutely positioned boxes add none. Build a menu or a modal as an in-flow block.
- **Background.** The frame is transparent over the chat background. The outermost element has no fill; cards and tiles give structure.
- **One scroll.** Content fits the frame without inner scroll areas. A table with many columns gets fewer columns or a narrower format.
- **Spacing scale.** 4, 8, 12, 16, 24 and 32px.

## Typography

| Element | Size | Weight | Color |
|---|---|---|---|
| `h1` / `h2` / `h3` / `h4` | 20 / 17 / 15 / 14px | 500 | text |
| Body, fields | 14px, line height 1.5 | 400 | text |
| Buttons | 14px | 500 | text |
| `small`, `label` class | 13px | 400 | muted |
| `th` | 13px | 500 | muted |
| `code` | 13px mono | 400 | text |
| `stat` class | 26px, tabular numbers | 600 | text |

- Weights: 400 for text and labels, 500 for titles, buttons and node names.
- The smallest text is 12px.
- Widths of the interface font: about 6px per character at 12px and 7px per character at 14px, for mixed text in sentence case.
- **Sentence case** everywhere: titles, labels, buttons, legends, axis titles and node names. Capitalize only the first word and proper nouns.
- Emphasis comes from weight 500 or from `--color-text` beside muted text. Names of code go in `<code>`.
- Tables, `stat` values and slider values already use tabular numbers. Add `font-variant-numeric: tabular-nums` to other columns of numbers.

## Theme

Onyx sets these CSS variables on `:root` and updates them live when the user switches between light and dark mode:

| Variable | Use |
|---|---|
| `--color-text` | Main text and outlines |
| `--color-text-muted` | Labels, captions, axis text |
| `--color-background` | The chat background behind the visual |
| `--color-surface` | A filled panel or tile, one step above the background |
| `--color-border` | Hairlines: card edges, dividers, grid lines |
| `--color-accent` | The one highlight, selected states, accent fills |
| `--color-on-accent` | Text on an accent fill |
| `--color-positive` / `--color-negative` / `--color-warning` | Good, bad and caution states |
| `--color-series-1` … `--color-series-8` | Data series and categories, in order |
| `--color-series-muted` | De-emphasized marks beside a highlight, node outlines |
| `--font-sans` / `--font-mono` | Interface text and code |
| `--radius` | The 12px corner radius of cards |

- Every color comes from a variable or a tone class, so the visual reads in both modes. For a custom color, write `light-dark(<light value>, <dark value>)`: the frame sets `color-scheme`, so the right value applies in each mode.
- Mix tints from the variables: `color-mix(in srgb, var(--color-accent) 14%, transparent)`.
- Text on an accent fill takes `--color-on-accent`. Text on a tone fill takes `--tone-text`.
- **Dark mode test.** Before you call, picture the background as near black, then as near white. Every text, line and fill must still read in both.
- CSS and SVG update by themselves when the mode changes, and Chart.js charts redraw. A canvas that you draw yourself redraws in `window.onyx.onThemeChange(callback)`. `window.onyx.theme` gives `{ mode, variables }` now.
- A canvas accepts the same colors as CSS: variables, `color-mix()`, `light-dark()`, and tone variables when the canvas sits in a `tone-N` element, such as `ctx.fillStyle = "var(--color-series-1)"`. The frame resolves them where the canvas sits, for the current mode. A canvas font takes the family name: `` ctx.font = `500 13px ${onyx.theme.variables["--font-sans"]}` ``.

## Color by meaning

- **Status colors follow meaning, not direction.** `--color-positive` for a good change, `--color-negative` for a bad one: falling churn is positive, rising cost is negative. Add a sign, an icon or a word, so the status reads without color.
- **Reserved tones.** `tone-3` (green), `tone-5` (red) and `tone-4` (amber) carry success, failure and warning. General categories take `tone-2`, `tone-6`, `tone-1` and `tone-7` first.
- **One series is one color.** For emphasis, highlight one item in `--color-accent` and mute the rest in `--color-series-muted`.
- **Categories keep their colors** in every view of one answer.

## Icons

The Tabler outline icon font loads when the visual first uses its classes: `<i class="ti ti-database" aria-hidden="true"></i>`.

- Use outline names only, such as `ti-database`, `ti-server`, `ti-users`, `ti-calendar`, `ti-mail`, `ti-search`, `ti-settings`, `ti-check`, `ti-x`, `ti-alert-triangle`, `ti-info-circle`, `ti-trending-up`, `ti-external-link`, `ti-chart-bar`, `ti-file-text` and `ti-lock`.
- The icon takes the text color and the font size: 16–20px beside text, up to 24px as a decoration.
- A decorative icon has `aria-hidden="true"`. A button that shows only an icon has an `aria-label`.
- Icons replace emoji, so symbols match the interface. In an SVG drawing, draw simple shapes.
- A one-sided accent bar (`border-left: 3px solid var(--color-accent)`) has square corners.

## Words

- Buttons start with a verb and have up to four words: "Send choices", "Explain this step".
- A button that sends a message to the chat ends with the `ti-arrow-up-right` icon.
- An error says what happened, then what to do: "The end date is before the start. Choose a later end date."
- A placeholder gives a real example: "e.g. Lisbon, Portugal".

## Numbers and data

- **Plot real data:** the values from the conversation, files or tool results. When values are estimates or illustrative, the label line says so ("Estimated", "Illustrative values").
- **Round every number that the visual shows.** Pass each displayed value through `Math.round`, `toFixed` or `Intl.NumberFormat`; script math leaks long decimals.
- Choose the precision from the meaning: whole numbers for counts, 0–1 decimals for percentages, 0 or 2 decimals for money.
- Separate thousands: `value.toLocaleString()`. Shorten large values: `new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(1234567)` gives "1.2M".
- Write a negative amount with the sign before the currency symbol: "-$5M". `Intl.NumberFormat` with `style: "currency"` does this.
- State the unit once, in a label line or an axis title. Short units such as % stay with each value.
- Give a slider a `step`, so its values are already round.
- Format dates for people: `date.toLocaleDateString(undefined, { month: "short", day: "numeric" })`.

## Input and validation

- Every control has a visible label. Fields and sliders start with sensible defaults, so the first view already shows a result.
- Check the input in the handler before you act on it: required fields are filled, numbers are in range, dates are in order. For invalid input, show a 13px message in `--color-negative` next to the control, set `aria-invalid="true"` on the control, and stop. Clear the message when the user edits the field.
- A text input has a `maxlength` of about 200, and a `textarea` about 1,000. One message holds at most three textareas, so it always stays under the 4,000-character limit.
- Write text that the user typed or pasted with `textContent`, so it shows as text.

## Talking to the chat

- `sendPrompt(text)` sends `text` to the chat as the user's next message. Use it for a step that needs you: "Explain the retry step in more detail", "Redraw this for 2025". Do local work in the script: filter, sort, toggle and recalculate.
- Call it directly in a click or key handler: each user action sends one message. The text is plain text of up to 4,000 characters; a longer message is dropped. It states every value that it refers to, so the chat history reads well on its own.
- After a send, change the button text to "Sent" and disable it.
- A link `<a href="https://…">` asks the user to confirm in the chat, then opens. `openLink(url)` does the same from a click handler. Web links (http and https) open this way.
- `window.onyx.sendPrompt` and `window.onyx.openLink` are the same functions.

## Environment

- The visual runs offline in a sandboxed frame. Put all data in the code, and show images as inline SVG or `data:` URLs.
- Onyx serves two libraries. Load them with these exact tags, before the scripts that use them:
  - `<script src="/widget-libs/chart.js"></script>` for charts (Chart.js 4, global `Chart`).
  - `<script src="/widget-libs/chartjs-adapter-date-fns.js"></script>` after Chart.js, for a time axis.
  - `<script src="/widget-libs/d3.js"></script>` for custom data visuals and layouts (D3 7, global `d3`).
- Network requests are not available, so write small helpers yourself.
- State lives in script variables for the life of the visual. Messages and confirmations show inline in the visual. Buttons act through click handlers on `<button type="button">`.
- An uncaught script error shows the user a notice, so keep scripts short and direct.

## Accessibility

- An SVG drawing has `role="img"` on its root, with a `<title>` (the subject) and a `<desc>` (one sentence on what it shows) as its first children.
- A canvas has `role="img"` and an `aria-label` that states the key values.
- Controls are native elements with visible labels. A region that updates from controls has `aria-live="polite"`.
- Meaning comes from a label, an icon, a shape or a dash pattern together with color.
- Motion follows the user's reduced-motion setting, from the system or from Onyx. The frame then holds CSS transitions and animations at their end state. A script animation checks `onyx.theme.reducedMotion` at the start and again in `onyx.onThemeChange`, because the user can change the setting while the visual shows.

## When nothing fits

Pick the closest module and adapt it. Then:

- For explanatory content, use an open layout on the background: steps, tiles or a small diagram, with the explanation in your reply.
- For a bounded object (a record, a receipt, a plan), use one `card` that holds the whole object.
- For numbers, use stat tiles, a chart or a table in a `card`.
- When a markdown table, a list or a mermaid block in the reply says it as well, write that in place of a visual. Use `show_widget` when the visual makes the answer clearer than text.

## Checklist before each call

1. The positions are planned; every streamed element is final.
2. The visual holds no explanatory prose; the reply introduces it and says what it shows.
3. Order: `<style>`, markup, `<script>`. Every text the reader reads is markup.
4. Every color is a variable, a tone or `light-dark()`. The dark mode test passes.
5. Text is 12px or larger, in sentence case, in the base scale; no custom rules for base elements.
6. Every number on screen is rounded and formatted, and comes from real data or is labeled as an estimate.
7. The layout wraps at 340px and stays under 1600px high.
8. SVG: `role="img"`, `<title>`, `<desc>`. Canvas: `role="img"` and `aria-label`.
9. Library tags are the exact `/widget-libs/` tags and come before the scripts that use them.

## Module: diagram

A diagram is one SVG drawing of boxes, zones and the links between them. You place the boxes on a grid; the frame centers their text, routes every named link around the boxes, places link labels and fits the view to the content.

### Mermaid or show_widget

Onyx renders a mermaid code block in the reply. Mermaid fits standard forms: flowcharts, sequence diagrams, state machines, entity relations, timelines and Gantt charts. The reader can copy and edit its source, and the layout is automatic.

`show_widget` fits a diagram with a deliberate layout: architecture with grouped zones, layered stacks, a map of a system with tones that mean something, an annotated illustration, or nodes that the user clicks to ask about.

| The user wants | Draw |
|---|---|
| "What are the steps", "walk me through the flow" | Flowchart: boxes in one direction |
| "What is the architecture", "where does X run" | Structure: zones that hold boxes |
| "Who calls whom, in what order" | A mermaid sequence diagram, or a short lane diagram |
| "How does X actually work" | Illustrative: the mechanism as shapes, with labels on one side |
| A database schema | A mermaid entity relation diagram |
| A cycle of stages with detail per stage | An HTML stepper (interactive module), or stages in a row with one return link |

### The SVG

```
<svg viewBox="0 0 680 H" role="img">
  <title>Subject of the diagram</title>
  <desc>One sentence on what the diagram shows.</desc>
  …
</svg>
```

- The `viewBox` is 680 wide. In the column, one unit is about one pixel, so the font sizes in this module are real sizes.
- The root has `role="img"`, then `<title>` and `<desc>` as its first children.
- The SVG has no background: it sits on the chat background. The frame supplies the arrowhead marker, the fonts and the text colors.
- Write the parts in this order: the legend and zone outlines, then the nodes, then the edges. An edge appears when both of its nodes exist.

### Nodes

```
<g class="node tone-2" id="api">
  <rect x="270" y="40" width="140" height="56"/>
  <text>API</text>
  <text>HTTP and auth</text>
</g>
```

- A `node` group has an `id`, one `rect` with `x`, `y`, `width` and `height`, and one or two `text` elements without coordinates. The frame centers the texts in the box as one block.
- The first text is the name: 14px, weight 600, in the tone's text color. The second is the note: 12px, muted.
- A box with a name only is 44 high; a box with a name and a note is 56 high. Boxes of one kind have one size.
- The frame draws the box: a 10px corner radius, a 1px line and the fill. Set its color with a `tone-N` class on the group. A `node` without a tone is neutral: the background fill with a `--color-series-muted` line.
- A node with `onclick="sendPrompt('Explain the API layer')"` shows a pointer and dims on hover. Make the main nodes clickable when the user can learn more about each one.

### Edges

```
<path class="edge" data-from="browser" data-to="api" data-label="HTTPS"/>
```

- `data-from` and `data-to` name node IDs. The frame draws the arrow from one box to the other with straight segments and as few bends as it can. It routes around the other boxes and the legend, and keeps clear of earlier edges.
- `class="edge dashed"` draws a dashed line: a different kind of link, such as async jobs or optional calls.
- `data-label` gives the edge a 12px muted label. The frame places it beside the line, away from the boxes, or on the line over a halo in the background color.
- An edge from a node to itself loops out of the right side of the box.
- Label at most one third of the edges, with one or two short words (at most 12 characters): a protocol, a verb or a condition such as "yes" and "no". An edge whose meaning is clear from its two boxes has no label.
- For a drawn arrow that is not between nodes, such as in an illustration, use `<path class="arr" d="…"/>`: a 1.5px line with the frame's arrowhead. A straight arrow that would pass through a box is routed around it.

### Zones

A zone groups the nodes that run in one place: a network, a cluster, a team. Draw it as a dashed `path` outline, with its name in a `ts` text at its top left:

```
<path d="M250 20H660V300H250Z" fill="none" stroke="var(--color-series-muted)" stroke-dasharray="4 4"/>
<text class="ts" x="266" y="42">Private network</text>
```

- The frame treats each `rect` as a box that edges route around, so a zone is a `path`.
- Keep 20 units of padding between the zone line and the boxes inside it, and 36 at the top for its name.
- At most two levels: a zone can hold boxes and one inner zone.

### Legend

A legend item is a `swatch` rect with its text, in a group that carries the tone:

```
<g class="tone-2"><rect class="swatch" x="520" y="20" width="10" height="10"/><text x="538" y="29">Services</text></g>
```

- The text is 13px and muted. The frame keeps edges away from legend items.
- Put the legend in an empty cell of the grid, usually the top right or the bottom row.
- Add a legend when two or more tones carry meaning. A diagram with one tone has no legend.

### Text widths

Measured widths of the interface font:

| Text | 12px, 400 | 14px, 400 | 14px, 600 |
|---|---|---|---|
| API | 17 | 20 | 21 |
| Worker | 40 | 47 | 48 |
| Postgres | 46 | 54 | 54 |
| Load balancer | 77 | 90 | 90 |
| Message queue | 83 | 97 | 98 |
| Background jobs | 90 | 105 | 105 |
| Authentication service | 120 | 140 | 142 |
| Validates the session token | 145 | 170 | 172 |
| 1,234,567 | 53 | 62 | 62 |

Rule of thumb: about 6px per character at 12px and 7px per character at 14px, for mixed text in sentence case. Capitals and wide letters (W, M) take up to 9.5px at 14px.

**Box width** = the larger of (name characters × 7) and (note characters × 6), plus 32 for padding. Round up to a multiple of 10, and use the widest box of a kind for all boxes of that kind. "Authentication service" with the note "Checks the session" needs 22 × 7 + 32 = 186, so 190.

### Layout on a grid

1. Count the boxes in the widest row and choose a box width from the text widths.
2. Check the row: boxes × width + gaps × gap ≤ 640. The content then fits between x = 20 and x = 660.
3. Gaps between boxes in a row: 40 for an unlabeled edge, and the label width plus 40 for a labeled one, so at least 80.
4. Gaps between rows: 48, and 64 when a labeled edge runs between the rows.
5. Column centers are evenly spaced; row tops step by the box height plus the row gap.

Rows that fit:

| Boxes | Width | Gap | Row |
|---|---|---|---|
| 2 | 200 | 240 | 640 |
| 3 | 160 | 80 | 640 |
| 4 | 130 | 40 | 640 |
| 5 | 104 | 30 | 640 |

- A flow runs in one direction: left to right for up to 4 steps, top to bottom for more. A long flow wraps to the next row, or runs down in a column.
- A tree has one level per row, with children centered under their parent. Size the widest level first; a parent sits over the middle of its children.
- Layers (a stack) are full-width boxes in rows: one box per layer, width 600 or 640.

### Complexity limits

- At most 5 boxes in a row, 4 rows and 12 nodes in one diagram. For more, draw an overview with the main boxes and one or two links, then one diagram per part, with text between them.
- A name is one to three words. A note is at most five words, or about 30 characters. Detail goes in the reply or in a `sendPrompt` click.
- Two or three tones per diagram, plus neutral nodes. A tone encodes a category (services, data stores, external systems), so all boxes of one kind share a tone, whatever their place in the flow. Neutral nodes are structural: clients, start and end, generic steps.
- Pick general categories from `tone-2`, `tone-6`, `tone-1` and `tone-7`. Keep `tone-3` (green), `tone-5` (red) and `tone-4` (amber) for success, failure and warning meanings.
- Text is 12px or larger and is horizontal.

### View size

The frame fits the view to the content when the code is complete: it adds room for anything that sticks out, and trims any margin wider than 15% of the view. Then the drawing scales to the column width. So:

1. Spread the content across the width, from about x = 20 to x = 660. A narrow layout is scaled up to fill the column, and its text grows with it. Lay a small flow out left to right.
2. Set the height to the bottom of the lowest box, zone or text plus 24.
3. Keep every coordinate at 0 or more.
4. Text with `text-anchor="end"` extends left from its `x`: check that x minus its width stays above 0. Prefer `text-anchor="start"` for labels in the left margin.

### Overlap check

Before you call, check each pair of elements that should stay apart:

1. **Box and box.** In a row, the right edge of each box (x + width) is at least the gap less than the x of the next box. Rows are at least 48 apart.
2. **Text and its box.** Each name and note fits its box with 16 units of padding on each side (use the text widths).
3. **Free text and boxes.** Zone names, legend text and annotations keep 8 units of clear space from every box and line.
4. **Legend and diagram.** The legend sits in a cell of the grid with no box or edge.
5. **Zone and contents.** The zone line keeps 20 units of padding from its boxes and 36 at the top.
6. **Labels.** Edge labels are few and short, so the frame finds room beside their lines.

### Illustrative diagrams

An illustrative diagram draws the mechanism: a cache as a row of slots, a queue as stacked messages, a request as a dot moving through layers.

- Draw shapes with `path`, `circle`, `ellipse` and `polygon`. A `rect` counts as a box that arrows route around, and a rect of 16 units or less counts as a legend key.
- Keep each shape simple: a path of about six segments or fewer.
- Color carries intensity or state: a tone for the active part, `--color-series-muted` for the rest.
- Labels sit on one side, usually the right, in `ts` text, each joined to its part by a `leader` line: `<path class="leader" d="M300 80H460"/>`. Keep 8 units between a label and any stroke.
- Use `t` and `th` for names and `ts` for notes. Text without a class is 14px in the text color.
- Color SVG text through a class or a `style` attribute, such as `style="fill: var(--tone-text)"`: the base styles set the text fill, and a style attribute or class takes precedence over a `fill` attribute.
- When the subject has a control (a rate, a size, a switch), draw the illustration in an HTML visual with an inline SVG and a slider (interactive module).

### Example: architecture with a zone

Boxes 140 × 56. The browser and the legend form the left column at x = 20; the zone starts at x = 250 and holds two rows of two boxes. The HTTPS label sits in the 110-unit gap before the zone line.

```svg
<svg viewBox="0 0 680 300" role="img">
  <title>Request path through the private network</title>
  <desc>A browser calls the API through a load balancer; the API reads Postgres and queues jobs for a worker.</desc>
  <path d="M250 20H660V280H250Z" fill="none" stroke="var(--color-series-muted)" stroke-dasharray="4 4"/>
  <text class="ts" x="266" y="42">Private network</text>
  <g class="tone-2"><rect class="swatch" x="20" y="236" width="10" height="10"/><text x="38" y="245">Services</text></g>
  <g class="tone-6"><rect class="swatch" x="20" y="258" width="10" height="10"/><text x="38" y="267">Data stores</text></g>
  <g class="node" id="browser"><rect x="20" y="64" width="140" height="56"/><text>Browser</text><text>Web app</text></g>
  <g class="node tone-2" id="api" onclick="sendPrompt('Explain the API layer in this architecture')"><rect x="270" y="64" width="140" height="56"/><text>API</text><text>Auth and routing</text></g>
  <g class="node tone-6" id="db" onclick="sendPrompt('Explain how the API uses Postgres')"><rect x="490" y="64" width="140" height="56"/><text>Postgres</text><text>Primary data</text></g>
  <g class="node tone-6" id="queue"><rect x="270" y="196" width="140" height="56"/><text>Queue</text><text>Redis</text></g>
  <g class="node tone-2" id="worker"><rect x="490" y="196" width="140" height="56"/><text>Worker</text><text>Background jobs</text></g>
  <path class="edge" data-from="browser" data-to="api" data-label="HTTPS"/>
  <path class="edge" data-from="api" data-to="db"/>
  <path class="edge dashed" data-from="api" data-to="queue" data-label="jobs"/>
  <path class="edge" data-from="queue" data-to="worker"/>
</svg>
```

### Example: flowchart with a decision

A top-to-bottom flow with one decision. The main column is at x = 80 and the "no" branch at x = 420, so the content spans the width. The labels state the conditions.

```svg
<svg viewBox="0 0 680 330" role="img">
  <title>Password reset flow</title>
  <desc>A reset request checks the email address, then sends a link or shows a neutral message.</desc>
  <g class="node" id="start"><rect x="80" y="20" width="180" height="44"/><text>Reset requested</text></g>
  <g class="node tone-2" id="check"><rect x="80" y="112" width="180" height="56"/><text>Known email?</text><text>Look up the account</text></g>
  <g class="node tone-6" id="send"><rect x="80" y="248" width="180" height="56"/><text>Send link</text><text>Valid for 30 minutes</text></g>
  <g class="node" id="neutral"><rect x="420" y="248" width="200" height="56"/><text>Show message</text><text>Same text either way</text></g>
  <path class="edge" data-from="start" data-to="check"/>
  <path class="edge" data-from="check" data-to="send" data-label="yes"/>
  <path class="edge" data-from="check" data-to="neutral" data-label="no"/>
</svg>
```

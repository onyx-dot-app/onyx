## Module: diagram

A diagram is one SVG drawing of boxes, zones and the links between them. You place the boxes on a grid; the frame centers their text, routes every named link around the boxes, places link labels and trims empty bands above and below the content.

### Mermaid or show_widget

Onyx renders a mermaid code block in the reply. Mermaid fits standard forms: flowcharts, sequence diagrams, state machines, entity relations, timelines and Gantt charts. The reader can copy and edit its source, and the layout is automatic.

`show_widget` fits a diagram with a deliberate layout: architecture with grouped zones, layered stacks, a map of a system with tones that mean something, an annotated illustration, or nodes that the user clicks to ask about.

| The user wants | Draw |
|---|---|
| "What are the steps", "walk me through the flow" | Flowchart: boxes in one direction |
| "What is the architecture", "where does X run" | Structure: zones that hold boxes |
| "Who calls whom, in what order" | A mermaid sequence diagram |
| "How does X actually work" | Illustrative: the mechanism as shapes, with labels in a column |
| A database schema | A mermaid entity relation diagram |
| A cycle of stages with detail per stage | An HTML stepper (interactive module), or stages in a row with one return link |

### The parts

A diagram SVG is a closed set of parts:

1. `<title>` and `<desc>`, the first children of the root.
2. Zones: `rect` surfaces with a name.
3. A legend: `swatch` keys with their text.
4. `node` groups: one `rect` and one or two `text` elements each.
5. `edge` paths between node IDs.

The frame supplies the styles, the arrowheads and the routes. Write only these parts, in this order: an edge appears when both of its nodes exist.

### Plan first

Before the first tag, write down the plan in your head:

1. List the nodes, with a short name and an optional note each.
2. Assign each node a row and a column.
3. Choose one box size from the text widths below, and compute every `x` and `y` from the grid.
4. List the edges and the few that need a label.

Every streamed element is final. To change the layout, call `show_widget` again with a new title.

### The SVG

```
<svg viewBox="0 0 680 H" role="img">
  <title>Subject of the diagram</title>
  <desc>One sentence on what the diagram shows.</desc>
  …
</svg>
```

- The `viewBox` is 680 wide. In the column, one unit is about one pixel, so the font sizes in this module are real sizes.
- `H` is the bottom of the lowest box, zone or text plus 24. The frame keeps the view's width and scale; it trims an empty band at the top as soon as content shows, and one at the bottom when the code completes.
- Keep every coordinate at 0 or more, and the content between x = 20 and x = 660.
- The SVG has no background: it sits on the chat background.

### Nodes

```
<g class="node tone-2" id="api">
  <rect x="270" y="40" width="140" height="56"/>
  <text>API</text>
  <text>HTTP and auth</text>
</g>
```

- A `node` group has an `id`, one `rect` with `x`, `y`, `width` and `height`, and one or two `text` elements without coordinates. The frame centers the texts in the box as one block.
- The first text is the name, in the tone's text color. The second is the note: 12px, muted.
- A box with a name only is 44 high; a box with a name and a note is 56 high. All boxes of one diagram have one width, and boxes of one kind have one height.
- The frame draws the box: a 10px corner radius, a 1px line and the fill. Set its color with a `tone-N` class on the group. A `node` without a tone is neutral: the background fill with a `--color-series-muted` line. A `fill`, `stroke` or `rx` attribute that you set on the rect wins over these defaults.
- A node with `onclick="sendPrompt('Explain the API layer')"` shows a pointer and dims on hover. The frame makes it a button for the keyboard: Tab reaches it, and Enter or Space clicks it. Make the main nodes clickable when the user can learn more about each one.

### Edges

```
<path class="edge" data-from="browser" data-to="api" data-label="HTTPS"/>
```

- `data-from` and `data-to` name node IDs. The frame draws the arrow from one box to the other with straight segments and as few bends as it can. It routes around the other boxes and the legend, keeps clear of earlier edges, and gives each edge its own point on a box side.
- `class="edge dashed"` draws a dashed line: a different kind of link, such as async jobs or optional calls.
- `data-label` gives the edge a 12px muted label. The frame places it beside the line, away from the boxes, or on the line over a halo, and breaks a long label into two lines when room is short.
- An edge from a node to itself loops out of the right side of the box.
- By default, label at most one third of the edges, with one or two short words (at most 12 characters): a protocol, a verb or a condition such as "yes" and "no". When the user asks for labels, label every edge in one or two words and widen the gaps to fit them.
- The frame lays a diagram out once, when the code completes. A script that moves shapes later moves their texts and lines itself; parts that move are plain shapes, not `node` or `edge`.

### Text near edges

A free text within about 40 units of an edge, and nearer that edge than any box, becomes the edge's label, and the frame may move it. Keep zone names and annotations nearer their own box than any edge, or more than 40 units from every edge. Text inside a box or a legend item stays where you put it.

### Zones

A zone groups the nodes that run in one place: a network, a cluster, a team. Draw it as a `rect` around its boxes, with its name in a `ts` text at its top left:

```
<rect x="250" y="20" width="410" height="280" rx="12" fill="none" stroke="var(--color-series-muted)" stroke-dasharray="4 4"/>
<text class="ts" x="266" y="42">Private network</text>
```

- A rect around other boxes is a surface: edges cross its line, and labels can sit on it.
- A filled zone takes a soft fill: `fill="var(--color-surface)"` with no stroke, or a tone with `--tone-fill`.
- Keep 20 units of padding between the zone line and the boxes inside it, and 36 at the top for its name.
- At most two levels: a zone can hold boxes and one inner zone.

### Legend

A legend item is a `swatch` rect with its text, in a group that carries the tone:

```
<g class="tone-2"><rect class="swatch" x="20" y="236" width="10" height="10"/><text x="38" y="245">Services</text></g>
```

- The text is 13px and muted. The frame keeps edges away from legend items, and moves a legend that sits far below the drawing up under it.
- Put the legend in an empty cell of the grid, usually the bottom left or the top right.
- Add a legend when two or more tones carry meaning. A diagram with one tone or none has no legend.

### Text widths

Measured widths of the interface font, in px:

| Text | 12px, 400 | 14px, 400 | 14px, 500 |
|---|---|---|---|
| API | 17 | 20 | 20 |
| Worker | 40 | 47 | 47 |
| Postgres | 46 | 54 | 54 |
| Load balancer | 77 | 90 | 90 |
| Message queue | 83 | 97 | 97 |
| Background jobs | 90 | 105 | 105 |
| Authentication service | 120 | 140 | 141 |
| Validates the session token | 145 | 170 | 171 |
| 1,234,567 | 53 | 62 | 62 |

- Rule of thumb: about 6px per character at 12px and 7px per character at 14px, for mixed text in sentence case. Capitals and wide letters (W, M) take up to 9.5px at 14px.
- Chinese, Japanese and Korean characters take about 1 em each: 14px per character at 14px.
- Formulas, subscripts, superscripts and symbols take about 40% more than the rule of thumb.

**Box width** = the larger of (name characters × 7) and (note characters × 6), plus 32 for padding. Round up to a multiple of 10. "Authentication service" with the note "Checks the session" needs 22 × 7 + 32 = 186, so 190.

### Layout on a grid

1. Count the boxes in the widest row and choose the box width from the text widths.
2. Check the row: boxes × width + gaps × gap ≤ 640, so the content fits between x = 20 and x = 660.
3. Gaps between boxes in a row: 40 for an unlabeled edge, and the label width plus 40 for a labeled one, so at least 80.
4. Gaps between rows: 48, and 64 when a labeled edge runs between the rows.
5. Column lefts step by the box width plus the gap; row tops step by the box height plus the row gap.

Rows that fit:

| Boxes | Width | Gap | Row |
|---|---|---|---|
| 2 | 200 | 240 | 640 |
| 3 | 160 | 80 | 640 |
| 4 | 130 | 40 | 640 |
| 5 | 96 | 40 | 640 |

- A flow runs in one direction: left to right for up to 4 steps, top to bottom for more. A long flow wraps to the next row, or runs down in a column.
- A tree has one level per row, with children centered under their parent. Size the widest level first; a parent sits over the middle of its children.
- Layers (a stack) are full-width boxes in rows: one box per layer, width 600 or 640.
- A small diagram stays at true size: center it, or lay it out left to right.

### Complexity limits

- At most 5 boxes in a row, 4 rows and 12 nodes in one diagram. For more, draw an overview with the main boxes and one or two links, then one diagram per part, with text between them.
- A name is one to three words. A note is at most five words, or about 30 characters. Detail goes in the reply or in a `sendPrompt` click.
- Two or three tones per diagram, plus neutral nodes. A tone encodes a category (services, data stores, external systems), so all boxes of one kind share a tone, whatever their place in the flow. Neutral nodes are structural: clients, start and end, generic steps. A flow of generic steps is all neutral, with at most one tone for the step that the reader must notice.
- Follow the reserved tones of the core guide: `tone-3`, `tone-5` and `tone-4` for success, failure and warning.
- Text is 12px or larger and is horizontal.

### Overlap check

Before you call, check each pair of elements that should stay apart:

1. **Box and box.** In a row, the right edge of each box (x + width) is at least the gap less than the x of the next box. Rows are at least 48 apart.
2. **Text and its box.** Each name and note fits its box with 16 units of padding on each side.
3. **Free text and edges.** Zone names and annotations sit nearer their box than any edge, or more than 40 units from every edge.
4. **Legend and diagram.** The legend sits in a cell of the grid with no box or edge.
5. **Zone and contents.** The zone line keeps 20 units of padding from its boxes and 36 at the top.
6. **Text with `text-anchor="end"`** extends left from its `x`: x minus its width stays above 0.

### Illustrative diagrams

An illustrative diagram draws the mechanism: a cache as a row of slots, a queue as stacked messages, layers of a network as stacked bands.

- Draw in x = 20 to 480, and put the labels in a column from x = 500, with `text-anchor="start"`, each joined to its part by a `leader` line: `<path class="leader" d="M420 80H496"/>`.
- Draw shapes with `path`, `circle`, `ellipse` and `polygon`. A `rect` counts as a box, and a rect of 16 units or less counts as a legend key.
- An `arr` arrow or any line with an arrowhead that crosses a box is redrawn between the boxes nearest its ends. To draw a line that passes through shapes, draw those shapes as `path`s.
- A line `path` has `fill="none"`.
- Keep each shape simple: a path of about six segments or fewer.
- Color carries intensity or state: a tone for the active part, `--color-series-muted` for the rest.
- Use `t` and `th` for names and `ts` for notes; keep 8 units between a label and any stroke.
- When the subject has a control (a rate, a size, a switch), draw the illustration in an HTML visual with an inline SVG and a slider (interactive module).

### Example: architecture with a zone

Boxes 140 × 56. The browser and the legend form the left column at x = 20; the zone starts at x = 250 and holds two rows of two boxes. The HTTPS label sits in the 100-unit gap before the zone line.

```svg
<svg viewBox="0 0 680 304" role="img">
  <title>Request path through the private network</title>
  <desc>A browser calls the API; the API reads Postgres and queues jobs for a worker.</desc>
  <rect x="250" y="20" width="410" height="264" rx="12" fill="none" stroke="var(--color-series-muted)" stroke-dasharray="4 4"/>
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

A top-to-bottom flow with one decision. All boxes are 200 × 56 and neutral, except the decision, which takes `tone-2` because it is the step that the reader must notice. The labels state the conditions.

```svg
<svg viewBox="0 0 680 328" role="img">
  <title>Password reset flow</title>
  <desc>A reset request checks the email address, then sends a link or shows a neutral message.</desc>
  <g class="node" id="start"><rect x="80" y="20" width="200" height="56"/><text>Reset requested</text><text>From the sign-in page</text></g>
  <g class="node tone-2" id="check"><rect x="80" y="132" width="200" height="56"/><text>Known email?</text><text>Look up the account</text></g>
  <g class="node" id="send"><rect x="80" y="248" width="200" height="56"/><text>Send link</text><text>Valid for 30 minutes</text></g>
  <g class="node" id="neutral"><rect x="420" y="248" width="200" height="56"/><text>Show message</text><text>Same text either way</text></g>
  <path class="edge" data-from="start" data-to="check"/>
  <path class="edge" data-from="check" data-to="send" data-label="yes"/>
  <path class="edge" data-from="check" data-to="neutral" data-label="no"/>
</svg>
```

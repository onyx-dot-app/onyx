## Module: diagram

### Mermaid or show_widget

A mermaid code block is the quickest way to draw a flowchart, a sequence, a timeline or a state diagram, and the reader can copy and edit its source. `show_widget` suits diagrams with a custom layout: architecture diagrams with grouped zones, layered stacks, cycles, maps of a system and annotated illustrations.

### Layout on a grid

- Draw the diagram as one `<svg>` with a `viewBox` about 680 units wide.
- Plan a grid before drawing: fixed column centers (for example 120, 340, 560) and row centers (for example 60, 180, 300), with equal gaps of 40–60 units between boxes. Each box sits centered on a grid point, so edges and centers line up.
- Give every box in a row the same size: about 180 × 56 units for a name and a note.
- Read in one direction: top to bottom for layers and requests, left to right for a pipeline.
- Compute positions in a script when there are more than about eight boxes.

### Boxes and text

- A box is a rounded rectangle (`rx="10"`) with a 1px stroke. A neutral box has `fill="var(--color-background)"` and `stroke="var(--color-border)"`.
- A category box uses its series color: `fill` in that color at `fill-opacity="0.12"` and `stroke` in the full color. Two or three categories are plenty.
- The name is 14px at weight 500 in `--color-text`, centered; a note under it is 12px in `--color-text-muted`. Center with `text-anchor="middle"` and `dominant-baseline="central"`.
- Each label fits its box: about 7.5 units per character at 14px, plus 16 units of padding on each side. A name of one to four words keeps boxes small; details go in the note line.

### Arrows

Define one marker and use it on every connector:

```svg
<marker id="arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
  <path d="M0 0 L10 5 L0 10 z" fill="var(--color-text-muted)"/>
</marker>
```

- Each arrow starts on the edge of one box and ends exactly on the edge of the next: compute the end points from the box positions, such as the bottom center `(x, y + h/2)` and the top center of the box below.
- Routes are straight or right-angled (`H`, `V`) and run through the gaps between boxes. A route that would cross a box goes around it, along the gap.
- Connectors are 1.5px in `--color-text-muted`. A dashed line (`stroke-dasharray="4 4"`) marks a different kind of link.
- An arrow label is 12px muted text placed beside the line, in the gap.

### Legend

A legend sits in its own clear area, such as a row above the diagram or a corner where no box or route passes: a small swatch in each category's style and its name.

### Example

```svg
<svg viewBox="0 0 680 230" role="img" font-family="var(--font-sans)">
  <title>Request flow: browser to API to Postgres and Redis</title>
  <defs><marker id="arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="var(--color-text-muted)"/></marker></defs>
  <g text-anchor="middle" dominant-baseline="central">
    <rect x="250" y="10" width="180" height="56" rx="10" fill="var(--color-background)" stroke="var(--color-border)"/>
    <text x="340" y="30" font-size="14" font-weight="500" fill="var(--color-text)">Browser</text>
    <text x="340" y="48" font-size="12" fill="var(--color-text-muted)">Client app</text>
    <rect x="250" y="164" width="180" height="56" rx="10" fill="var(--color-series-2)" fill-opacity="0.12" stroke="var(--color-series-2)"/>
    <text x="340" y="184" font-size="14" font-weight="500" fill="var(--color-text)">API</text>
    <text x="340" y="202" font-size="12" fill="var(--color-text-muted)">HTTP and auth</text>
    <rect x="30" y="164" width="180" height="56" rx="10" fill="var(--color-series-3)" fill-opacity="0.12" stroke="var(--color-series-3)"/>
    <text x="120" y="184" font-size="14" font-weight="500" fill="var(--color-text)">Postgres</text>
    <text x="120" y="202" font-size="12" fill="var(--color-text-muted)">Primary data</text>
    <rect x="470" y="164" width="180" height="56" rx="10" fill="var(--color-series-3)" fill-opacity="0.12" stroke="var(--color-series-3)"/>
    <text x="560" y="184" font-size="14" font-weight="500" fill="var(--color-text)">Redis</text>
    <text x="560" y="202" font-size="12" fill="var(--color-text-muted)">Cache</text>
  </g>
  <g stroke="var(--color-text-muted)" stroke-width="1.5" fill="none" marker-end="url(#arrow)">
    <path d="M340 66 V164"/><path d="M250 192 H210"/><path d="M430 192 H470"/>
  </g>
  <text x="350" y="115" font-size="12" fill="var(--color-text-muted)">HTTPS</text>
</svg>
```

## Module: diagram

### Mermaid or show_widget

A mermaid code block is the quickest way to draw a flowchart, a sequence, a timeline or a state diagram, and the reader can copy and edit its source. `show_widget` suits diagrams with a custom layout: architecture diagrams with grouped zones, layered stacks, cycles, maps of a system, annotated illustrations and diagrams with icons.

### Layout

- Draw diagrams as SVG with a `viewBox` about 680 units wide and `width="100%"`. Plan a grid first: fixed column and row positions, equal gaps (24–40 units), and aligned centers. Calculate positions in a script when there are more than a few nodes.
- Read in one direction: left to right for a flow, top to bottom for layers.
- Group related nodes in a zone: a rectangle with `fill="var(--color-surface)"`, `stroke="var(--color-border)"`, rounded corners and a label at its top left.
- Nodes are rounded rectangles (`rx="8"`) with `stroke="var(--color-border)"` and a surface fill. Mark the one or two key nodes with `stroke="var(--color-accent)"` and a 2 px stroke.
- Size each box to its text: about 7.5 units per character at 13 px, plus 16 units of padding on each side. Use two lines (`<tspan x=… dy="1.2em">`) instead of a box wider than 200 units.

### Arrows

Define one marker and use it on every connector:

```svg
<defs>
  <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
    <path d="M0 0 L10 5 L0 10 z" fill="var(--color-text-muted)"/>
  </marker>
</defs>
<path d="M200 60 H280" stroke="var(--color-text-muted)" stroke-width="1.5" fill="none" marker-end="url(#arrow)"/>
```

- Connect box edges, not centers, and end each arrow 2 units before the box.
- Use straight or right-angled paths (`H`, `V`) for clean routes; use a gentle curve (`Q`) only where two routes would cross.
- Label an arrow with small text (12 px, `--color-text-muted`) on a background-colored rectangle at its midpoint.
- Show different kinds of links with a dash pattern (`stroke-dasharray="4 4"`) and a short legend.

### Text

- Use `font-family="var(--font-sans)"`, 13–14 px for node names and 12 px for notes, `fill="var(--color-text)"`.
- Center labels with `text-anchor="middle"` and `dominant-baseline="middle"`.
- Keep labels short: a name of one to four words, and details in a note below.

### Example

```svg
<svg viewBox="0 0 680 160" width="100%" role="img" font-family="var(--font-sans)">
  <title>Request flow: browser to API to database</title>
  <defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
    <path d="M0 0L10 5L0 10z" fill="var(--color-text-muted)"/></marker></defs>
  <g font-size="14" text-anchor="middle" dominant-baseline="middle" fill="var(--color-text)">
    <rect x="20" y="50" width="160" height="60" rx="8" fill="var(--color-surface)" stroke="var(--color-border)"/>
    <text x="100" y="80">Browser</text>
    <rect x="260" y="50" width="160" height="60" rx="8" fill="var(--color-surface)" stroke="var(--color-accent)" stroke-width="2"/>
    <text x="340" y="80">API server</text>
    <rect x="500" y="50" width="160" height="60" rx="8" fill="var(--color-surface)" stroke="var(--color-border)"/>
    <text x="580" y="80">Postgres</text>
  </g>
  <g stroke="var(--color-text-muted)" stroke-width="1.5" marker-end="url(#a)">
    <path d="M182 80H258"/><path d="M422 80H498"/>
  </g>
  <g font-size="12" fill="var(--color-text-muted)" text-anchor="middle">
    <text x="220" y="70">HTTPS</text><text x="460" y="70">SQL</text>
  </g>
</svg>
```

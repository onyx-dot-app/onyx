## Module: diagram

### Mermaid or show_widget

A mermaid code block is the quickest way to draw a flowchart, a sequence, a timeline or a state diagram, and the reader can copy and edit its source. `show_widget` suits diagrams with a custom layout: architecture diagrams with grouped zones, layered stacks, cycles, maps of a system and annotated illustrations.

### Classes

The page styles diagram parts, so the SVG stays short:

- `<g class="node tone-2">` with a `rect`, then a `text` for the name and a `text` for the note: a box in the tone's fill and line, the name in the tone's text color at weight 600, the note under it. A `node` without a tone is neutral.
- `<path class="edge">`: a 1.25px muted line with an arrowhead at its end. `edge dashed` marks a different kind of link.
- `<text class="edge-label">`: small muted text on or beside an edge.
- `<rect class="swatch">` inside a `tone-N` group: a legend key.

### Layout recipe

- Use one box size for the whole diagram, and place every box on a grid.
- Column centers step by the box width plus 40; row centers step by the box height plus 50.
- Fit the columns to the 680-unit `viewBox` width: for example 3 columns of 160, 4 of 130, or 5 of 108 with short names.
- A long sequence wraps to the next row or runs top to bottom. A tree has one level per row, with children centered under their parent.
- An arrow starts at the center of one box edge and ends at the center of another, with only `H` and `V` segments that run through the gaps between rows and columns.
- The legend sits in an empty cell of the grid.
- A name is one to three words; details go in the note line.

### Example

Boxes of 160 × 56 on columns 140, 340, 540 and rows 48, 154:

```svg
<svg viewBox="0 0 680 210" role="img" font-family="var(--font-sans)">
  <title>Request flow: browser to API, API to Postgres and the worker</title>
  <g class="tone-2"><rect class="swatch" x="470" y="30" width="10" height="10"/><text class="edge-label" x="488" y="39">Services</text></g>
  <g class="tone-3"><rect class="swatch" x="470" y="52" width="10" height="10"/><text class="edge-label" x="488" y="61">Data stores</text></g>
  <g class="node"><rect x="60" y="20" width="160" height="56"/><text x="140" y="40">Browser</text><text x="140" y="58">Client app</text></g>
  <g class="node tone-2"><rect x="260" y="20" width="160" height="56"/><text x="340" y="40">API</text><text x="340" y="58">HTTP and auth</text></g>
  <g class="node tone-3"><rect x="60" y="126" width="160" height="56"/><text x="140" y="146">Postgres</text><text x="140" y="164">Primary data</text></g>
  <g class="node tone-2"><rect x="460" y="126" width="160" height="56"/><text x="540" y="146">Worker</text><text x="540" y="164">Background jobs</text></g>
  <path class="edge" d="M220 48 H260"/>
  <path class="edge" d="M340 76 V101 H140 V126"/>
  <path class="edge dashed" d="M340 76 V101 H540 V126"/>
  <text class="edge-label" x="350" y="96">SQL</text>
</svg>
```

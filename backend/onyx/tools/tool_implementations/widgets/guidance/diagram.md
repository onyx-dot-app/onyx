## Module: diagram

### Mermaid or show_widget

A mermaid code block is the quickest way to draw a flowchart, a sequence, a timeline or a state diagram, and the reader can copy and edit its source. `show_widget` suits diagrams with a custom layout: architecture diagrams with grouped zones, layered stacks, cycles, maps of a system and annotated illustrations.

### Classes

The page lays out and styles the diagram parts, so the SVG holds only the boxes and their links:

- `<g class="node tone-2" id="api">` with a `rect`, then a `text` for the name and a `text` for the note: a box in the tone's fill and line, the name in the tone's text color at weight 600, the note under it. The page centers the texts in the box. A `node` without a tone is neutral.
- `<path class="edge" data-from="browser" data-to="api" data-label="HTTPS"/>`: an arrow from one node to another. The page routes it around the other boxes with straight segments and places its label beside it. `edge dashed` marks a different kind of link.
- `<rect class="swatch">` inside a `tone-N` group, with a `text`: a legend key.

### Layout recipe

- Use one box size for the whole diagram, and place every box on a grid.
- Column centers step by the box width plus 40, and plus 100 where a labeled link runs between the columns; row centers step by the box height plus 50.
- Fit the columns to the 680-unit `viewBox` width: for example 3 columns of 160 with labeled links between them, or 4 of 130 or 5 of 100 with short names and unlabeled links.
- A long sequence wraps to the next row or runs top to bottom. A tree has one level per row, with children centered under their parent.
- The legend sits in an empty cell of the grid.
- A name is one to three words; details go in the note line.

### Example

Boxes of 140 × 56 on columns 100, 340, 580 and rows 48, 154:

```svg
<svg viewBox="0 0 680 210" role="img" font-family="var(--font-sans)">
  <title>Request flow: browser to API, API to Postgres and the worker</title>
  <g class="tone-2"><rect class="swatch" x="520" y="30" width="10" height="10"/><text x="538" y="39">Services</text></g>
  <g class="tone-3"><rect class="swatch" x="520" y="52" width="10" height="10"/><text x="538" y="61">Data stores</text></g>
  <g class="node" id="browser"><rect x="30" y="20" width="140" height="56"/><text>Browser</text><text>Client app</text></g>
  <g class="node tone-2" id="api"><rect x="270" y="20" width="140" height="56"/><text>API</text><text>HTTP and auth</text></g>
  <g class="node tone-3" id="db"><rect x="30" y="126" width="140" height="56"/><text>Postgres</text><text>Primary data</text></g>
  <g class="node tone-2" id="worker"><rect x="510" y="126" width="140" height="56"/><text>Worker</text><text>Background jobs</text></g>
  <path class="edge" data-from="browser" data-to="api" data-label="HTTPS"/>
  <path class="edge" data-from="api" data-to="db" data-label="SQL"/>
  <path class="edge dashed" data-from="api" data-to="worker" data-label="jobs"/>
</svg>
```

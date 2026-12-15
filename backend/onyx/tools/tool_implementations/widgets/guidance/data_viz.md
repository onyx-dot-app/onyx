## Module: data_viz

A good data visual answers one question at a glance. Say the question in the heading ("Which region grew fastest?"), and let the form make the answer obvious.

### Choosing the form

| Question | Form |
|---|---|
| Compare amounts across categories | Horizontal bar chart, sorted by value |
| Change over time | Line chart; area chart for one total |
| Parts of a whole, 2–5 parts | Stacked bar, or a doughnut with labeled slices |
| Relation between two measures | Scatter plot; bubble size for a third |
| Distribution | Histogram or box plot |
| Flows between stages | Sankey or funnel |
| Hierarchy | Treemap or sunburst |
| A few key numbers | Stat tiles: a large value, a label and the change |

A small table is the best form when the reader needs exact values. A chart with one bar or two numbers is clearer as stat tiles.

### Labeling

- Label each axis with its measure and unit, or put the unit in the heading.
- Label lines and bars directly, at their end, so the reader does not match colors to a legend.
- Round values to the precision that matters (1.2M, 34%). Use thousands separators.
- Sort categories by value unless they have a natural order (time, size bands, rankings).
- Annotate the point that answers the question: a short note next to the peak, the outlier or the target line.

### Color

- Use `--color-series-1` … `--color-series-8` in order for categories. Eight is the most a reader can tell apart; group the rest as "Other".
- To highlight one item, give it `--color-accent` and the others `--color-text-muted` at low opacity.
- For good and bad values, use `--color-positive` and `--color-negative`, with a sign or arrow as well.
- For a sequential scale, interpolate the opacity of one series color, for example from 0.15 to 1.

### D3 for custom forms

Load `<script src="/widget-libs/d3.js"></script>` for treemaps, sankeys made from links, force layouts, maps from inline GeoJSON, and custom scales. D3 writes SVG, so CSS variables style it directly and theme changes need no redraw.

```html
<svg id="v" viewBox="0 0 640 280" width="100%" role="img">
  <title>Revenue share by product</title>
</svg>
<script src="/widget-libs/d3.js"></script>
<script>
  const data = { name: "all", children: [
    { name: "Search", value: 42 }, { name: "Chat", value: 31 },
    { name: "Agents", value: 18 }, { name: "Other", value: 9 } ] };
  const root = d3.treemap().size([640, 280]).padding(2)(
    d3.hierarchy(data).sum((d) => d.value).sort((a, b) => b.value - a.value));
  const cell = d3.select("#v").selectAll("g").data(root.leaves()).join("g")
    .attr("transform", (d) => `translate(${d.x0},${d.y0})`);
  cell.append("rect").attr("width", (d) => d.x1 - d.x0).attr("height", (d) => d.y1 - d.y0)
    .attr("rx", 4).attr("fill", (d, i) => `var(--color-series-${i + 1})`);
  cell.append("text").attr("x", 8).attr("y", 20).attr("fill", "var(--color-background)")
    .style("font", "600 13px var(--font-sans)").text((d) => `${d.data.name} ${d.value}%`);
</script>
```

Tooltips are HTML elements positioned over the SVG, with `--color-surface`, `--color-border` and `--radius`. Every value in a tooltip is also readable without it.

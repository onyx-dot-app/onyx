## Module: data_viz

A good data visual answers one question at a glance. Say the question in the title ("Which region grew fastest?"), and let the form make the answer obvious.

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
| A few key numbers | Stat tiles: a `label`, a `stat` value and the change |

A small table is the best form when the reader needs exact values. One or two numbers read best as stat tiles in a `grid`.

### Labeling

- Label each axis with its measure and unit, or put the unit in the muted line under the title.
- Label lines and bars directly, at their end, so the reader reads the name next to the mark.
- Round values to the precision that matters (1.2M, 34%), with thousands separators.
- Annotate the point that answers the question: a short note next to the peak, the outlier or the target line.

### Color

- Use `--color-series-1` … `--color-series-8` in order for categories. Eight is the most a reader can tell apart; group the rest as "Other". Each series color stands out against the background in both modes.
- To highlight one item, give it `--color-accent` and the others `--color-border`.
- For good and bad values, use `--color-positive` and `--color-negative`, with a sign or arrow as well.
- For a sequential scale, vary the opacity of one series color, from about 0.15 to 1.
- A filled area that holds a label uses its series color at low opacity (`fill-opacity="0.16"`) with a 1px stroke in the full color, and the label in `--color-text`. The label then reads in both modes.

### D3 for custom forms

Load `<script src="/widget-libs/d3.js"></script>` for treemaps, sankeys built from links, force layouts, maps from inline GeoJSON and custom scales. D3 writes SVG, so CSS variables style it directly and theme changes need no redraw. The visual is HTML: a title, an empty `<svg>` that D3 fills, then the scripts.

```html
<h3>Revenue share by product</h3>
<svg id="share" viewBox="0 0 640 260" role="img" style="display: block; width: 100%; margin-top: 12px">
  <title>Revenue share by product: Search 42%, Chat 31%, Agents 18%, Other 9%</title>
</svg>
<script src="/widget-libs/d3.js"></script>
<script>
  const data = { children: [
    { name: "Search", value: 42 }, { name: "Chat", value: 31 },
    { name: "Agents", value: 18 }, { name: "Other", value: 9 } ] };
  const root = d3.treemap().size([640, 260]).paddingInner(6)(
    d3.hierarchy(data).sum((d) => d.value).sort((a, b) => b.value - a.value));
  const cell = d3.select("#share").selectAll("g").data(root.leaves()).join("g")
    .attr("transform", (d) => `translate(${d.x0},${d.y0})`);
  cell.append("rect")
    .attr("width", (d) => d.x1 - d.x0).attr("height", (d) => d.y1 - d.y0).attr("rx", 8)
    .attr("fill", (d, i) => `var(--color-series-${i + 1})`).attr("fill-opacity", 0.16)
    .attr("stroke", (d, i) => `var(--color-series-${i + 1})`);
  cell.append("text").attr("x", 12).attr("y", 24).attr("fill", "var(--color-text)")
    .style("font", "500 13px var(--font-sans)").text((d) => `${d.data.name} ${d.value}%`);
</script>
```

Tooltips are HTML elements positioned over the SVG, in a `card` with a `--color-background` fill. Every value in a tooltip is also readable without it.

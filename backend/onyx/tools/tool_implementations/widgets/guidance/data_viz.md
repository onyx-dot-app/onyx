## Module: data_viz

A good data visual answers one question at a glance. State the question or the finding in the title ("Which region grew fastest?", "Search drives 42% of revenue"), and choose the form that makes the answer obvious. Standard charts, stat tiles and dashboards use Chart.js and markup (chart module). This module covers the choice of form and custom forms with D3.

### The procedure

1. **Name the question** that the visual answers.
2. **Pick the form** from the tables below. Sometimes the best form is not a chart.
3. **Assign color by its job:** categorical, sequential, diverging, highlight or status.
4. **Label:** in a D3 visual, names next to the marks for up to 4 series; units in the label line; the answer annotated. Chart.js charts use their legend.
5. **Check:** real data, values rounded, labels clear of each other, colors readable in both modes.

Plot the data you have: values from the conversation, files or tool results. When values are estimates or illustrative, the label line says so.

### Choosing the form

When the data is small or exact values matter, a chart is often not the answer:

| The data | Form |
|---|---|
| One current value, maybe with a trend | A stat tile: `label`, `stat` value, a change line and a small sparkline |
| A handful of headline numbers | A `grid` of stat tiles |
| One ratio against a limit | A meter: a thin bar with a filled part, and the value as text |
| More than about 8 items that all matter | A table in a `card`, sorted, with the key column first |
| Exact values that the reader looks up | A table |

When a chart is right, the job of the data picks the form:

| Job | Form | Color |
|---|---|---|
| Compare amounts across categories | Bar chart, sorted; horizontal for long names | One color, or a highlight |
| Show change over time | Line chart; area for one total | One color per series |
| Tell several series apart | Grouped bars or a multi-line chart, up to 4 series | Categorical |
| Make one item the point | Bars or lines with one highlighted, the rest muted | Accent and muted |
| Above or below a baseline, change to a target | Diverging bars around zero | Diverging |
| Parts of a whole | Stacked bar; a doughnut for 2–5 parts; a treemap for many parts | Categorical |
| Before and after per item | Dumbbell: two dots on a line per item | One color in two strengths |
| Relation between two measures | Scatter plot; bubble size for a third | One color, or categorical for groups |
| Distribution | Histogram, or a strip of dots | One color |
| Values on a grid (day by hour, team by week) | Heatmap | Sequential |
| Flows between stages | Funnel for one path; Sankey for splits and merges | Categorical by source |
| Hierarchy | Treemap, or an indented tree | Categorical by top level |
| Many similar series | Small multiples: one small chart per item, on one scale | One color |

Bar charts, lines, scatter plots and doughnuts come from Chart.js. Treemaps, Sankeys, heatmaps, dumbbells, meters and small multiples are D3 or plain markup.

### Color by job

- **Categorical.** `--color-series-1` … `--color-series-8` in order, one per category. Eight is the most a reader tells apart; group the rest as "Other", or switch to small multiples. A category keeps its color in every view.
- **Sequential.** One series color, from light to strong, for magnitude: `color-mix(in srgb, var(--color-series-1) 20%, var(--color-background))` up to 100%. Use 4–6 steps, and show the scale in a small legend.
- **Diverging.** Two series colors on either side of a neutral middle: `--color-series-1` for below and `--color-series-5` for above, mixed toward the middle near zero. The middle is `color-mix(in srgb, var(--color-text) 8%, var(--color-background))`, a neutral gray in both modes.
- **One series is one color.** Bars of one series share one color.
- **Highlight.** `--color-accent` for the item that matters and `--color-series-muted` for the context. This is the strongest form of emphasis; use it when the story is about one item.
- **Status.** `--color-positive`, `--color-negative` and `--color-warning` by meaning (falling churn is positive), always with a sign, an arrow icon or a word. Keep status colors apart from categorical series in one chart.
- **Tones** for filled areas that hold text: `class="tone-2"` on a group, `var(--tone-fill)` for the fill, `var(--tone-line)` for a 1px line and `var(--tone-text)` for the label. A tone keeps text readable in both modes.

### Marks

- Bars are at most 20px thick, with 4px rounded ends and a square base. Leave a 2px gap in the background color between touching marks.
- Lines are 2px, with round joins. A dot at the end of a line marks the latest value.
- An area fill is the series color at about 15% strength.
- Grid lines are 1px in `--color-border`, horizontal only for a time axis.
- A reference line (target, average, limit) is 1.5px, dashed 6 on and 4 off, in `--color-text-muted`, and ends in its name and value.

### Labeling

- In a D3 visual, label up to 4 series directly: the name at the end of a line, the value at the end of a bar. For more series, add a legend of `swatch` keys. Chart.js charts keep their legend (chart module).
- Put the unit in the `label` line under the title, or in an axis title.
- Round values to the precision that matters: "1.2M", "34%", "$4.2k". Separate thousands.
- Annotate the answer: a short note next to the peak, the outlier or the point where a line crosses the target.
- Text is 12px or larger, horizontal and in sentence case. Long category names go on horizontal bars, where they have room.
- Text wears text colors: `--color-text` for values, `--color-text-muted` for axes and notes. A small colored key or the mark itself carries the series color.

### Sorting

- Sort categories by value, largest first, unless they have a natural order: time, size bands, ranks, stages of a funnel.
- In a stacked bar, put the largest or the most stable part at the base.
- In small multiples, order the panels by the value that matters, and say the order in the label line.
- In a table, sort by the key column and align numbers to the right.

### Small multiples

Small multiples show many similar series as a grid of small charts, all on one scale:

- Write each panel as markup: a name, the latest value and an empty `svg` for its line. Panels then stream in one by one, and the script only draws the lines.
- One shared scale for all panels, so the shapes compare. Say the scale in the label line.
- 2–4 panels per row with `grid-template-columns: repeat(auto-fit, minmax(150px, 1fr))`.

### D3 for custom forms

Load `<script src="/widget-libs/d3.js"></script>` for treemaps, Sankey layouts that you compute from links, heatmaps, force layouts, maps from inline GeoJSON and custom scales.

- Content is markup: the `h3` title, the `label` line and every text that does not depend on the layout. Then an `svg` with a `viewBox`, `width="100%"`, `role="img"`, `<title>` and `<desc>`. Then the data in its own script, then the library tag and the layout script. The reader sees the title and the scope while the layout loads.
- Size the `viewBox` 680 wide, so its text renders at true size, and as high as the drawing. The SVG keeps its own `viewBox`.
- D3 writes SVG, so CSS variables style it directly and theme changes need no redraw: `.attr("fill", "var(--tone-fill)")`.
- D3 axes draw in the interface font, with tick text at 11px in the text color. For 12px muted ticks, call `.call((g) => g.selectAll("text").attr("font-size", 12))` and set `.attr("color", "var(--color-text-muted)")` on the axis group. Remove the axis line of a value axis with `.call((g) => g.select(".domain").remove())`, so the grid lines carry the scale.
- Keep strokes inside the view: inset shapes at the edges by half their stroke width.
- Tooltips are HTML elements positioned over the SVG, in a `card` with a `--color-background` fill. Every value in a tooltip is also readable without it: in a label, the table view or the reply.
- **Maps.** The frame cannot load map borders. Show regional data as sorted bars, or as a tile grid of regions (one equal square per region, placed roughly where it lies). A hand-drawn schematic map has "Schematic" in its label line.

### Example: treemap with tones

The title, the label line and the SVG's title stream first; the data follows in its own script; the layout script draws the cells and their labels.

```html
<h3>Search drives 42% of revenue</h3>
<div class="label">Revenue share by product, fiscal 2026</div>
<svg id="share" viewBox="0 0 680 260" width="100%" role="img" style="display: block; margin-top: 12px">
  <title>Revenue share by product</title>
  <desc>Search 42%, Chat 31%, Agents 18%, Other 9%.</desc>
</svg>
<script>
  const data = { children: [
    { name: "Search", value: 42 }, { name: "Chat", value: 31 },
    { name: "Agents", value: 18 }, { name: "Other", value: 9 } ] };
</script>
<script src="/widget-libs/d3.js"></script>
<script>
  const root = d3.treemap().size([678, 258]).paddingInner(6)(
    d3.hierarchy(data).sum((d) => d.value).sort((a, b) => b.value - a.value));
  const cell = d3.select("#share").selectAll("g").data(root.leaves()).join("g")
    .attr("class", (d, i) => `tone-${[2, 6, 1, 7][i]}`)
    .attr("transform", (d) => `translate(${d.x0 + 1},${d.y0 + 1})`);
  cell.append("rect").attr("rx", 8)
    .attr("width", (d) => d.x1 - d.x0).attr("height", (d) => d.y1 - d.y0)
    .attr("fill", "var(--tone-fill)").attr("stroke", "var(--tone-line)");
  cell.append("text").attr("x", 14).attr("y", 26)
    .style("fill", "var(--tone-text)").style("font", "500 14px var(--font-sans)")
    .text((d) => d.data.name);
  cell.append("text").attr("x", 14).attr("y", 46)
    .style("fill", "var(--tone-text)").style("font", "400 13px var(--font-sans)")
    .text((d) => d.value + "%");
</script>
```

### Example: small multiples

Each panel is markup with its final name and value; the script draws the lines on one shared scale.

```html
<style>
  .multiples { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-top: 12px; }
  .multiples .tile svg { width: 100%; height: 40px; margin-top: 4px; overflow: visible; }
  .change { font-size: 13px; }
</style>
<h3>Signups by region</h3>
<div class="label">Weekly signups, last 12 weeks, one shared scale; sorted by latest week</div>
<div class="multiples">
  <div class="tile" data-series="30,32,35,34,38,41,43,45,48,50,54,58"><span class="label">North America</span><span class="stat">58</span><span class="change" style="color: var(--color-positive)">+93%</span><svg viewBox="0 0 120 40" preserveAspectRatio="none"></svg></div>
  <div class="tile" data-series="28,30,29,33,34,36,35,38,40,41,43,44"><span class="label">Europe</span><span class="stat">44</span><span class="change" style="color: var(--color-positive)">+57%</span><svg viewBox="0 0 120 40" preserveAspectRatio="none"></svg></div>
  <div class="tile" data-series="20,22,21,24,23,25,27,26,28,30,29,31"><span class="label">Asia Pacific</span><span class="stat">31</span><span class="change" style="color: var(--color-positive)">+55%</span><svg viewBox="0 0 120 40" preserveAspectRatio="none"></svg></div>
  <div class="tile" data-series="18,17,19,18,16,17,15,16,15,14,15,14"><span class="label">Latin America</span><span class="stat">14</span><span class="change" style="color: var(--color-negative)">-22%</span><svg viewBox="0 0 120 40" preserveAspectRatio="none"></svg></div>
</div>
<script>
  const tiles = [...document.querySelectorAll(".multiples .tile")];
  const series = tiles.map((tile) => tile.dataset.series.split(",").map(Number));
  const max = Math.max(...series.flat());
  tiles.forEach((tile, i) => {
    const values = series[i];
    const points = values.map((v, x) => `${(x / (values.length - 1)) * 120},${40 - (v / max) * 36}`);
    const svg = tile.querySelector("svg");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", `${tile.querySelector(".label").textContent}: ${values[0]} to ${values.at(-1)} signups a week`);
    svg.innerHTML = `<polyline points="${points.join(" ")}" fill="none" stroke="var(--color-series-1)" stroke-width="2" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>`;
  });
</script>
```

### Checklist

1. The title states the question or the finding; the label line states the unit and the scope.
2. The form fits the job of the data; small or exact data is a tile or a table.
3. Color has one job, and categories keep their colors in every view.
4. Up to 4 series in a D3 visual are labeled directly; the answer is annotated.
5. Every text that does not depend on the layout is markup; the data comes before the layout script.
6. Categories are sorted, unless their order is natural.
7. The data is real, or labeled as estimates; values are rounded; text is 12px or larger.
8. The SVG or canvas has `role="img"` and a label that states the key values.

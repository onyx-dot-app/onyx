## Module: chart

Chart.js draws standard charts on a canvas: bar, line, area, pie, doughnut, scatter, bubble and radar, with tooltips and a legend. Onyx themes it, colors the series, keeps it in step with light and dark mode, and gives each chart a table view.

### Choosing the form

Decide what the chart answers first. The answer picks the form:

| The question | Form |
|---|---|
| How do these categories compare? | Bar chart, sorted by value. Horizontal bars for long names or more than 8 categories |
| How did it change over time? | Line chart. An area chart for one total |
| How do a few series move together? | Line chart with up to 4 series |
| What is each part of the whole? | Stacked bar. A doughnut only for 2–5 parts |
| How do two measures relate? | Scatter plot. Bubble size for a third measure |
| Which one stands out? | Bar chart with one highlighted bar and the rest muted |
| One or a few key numbers | Stat tiles (`grid` of `tile`), not a chart |
| Exact values matter most | A table in a `card` |

For a custom form (treemap, Sankey, heatmap, small multiples), use the data_viz module and D3.

### The card

Each chart sits in a `card`:

1. An `h3` title that states the subject or the finding: "Revenue by quarter", "Support load peaks on Mondays".
2. A `label` line under it with the unit and the scope: "USD thousands, fiscal 2026".
3. A `chart` area that holds the canvas. It is 260px high; set another height on it with `style="height: 320px"`.

The frame puts a chart and table switch at the top right of a card that holds a chart. Keep the title short, so it leaves about 72px free at the right. The table view comes for free: it lists each category with one column per dataset, from the chart's own data. So give every dataset a `label`, and put the unit in the label line, because the table shows plain numbers. The switch needs the canvas in its own wrapper inside the card (the `chart` area) and 1–40 category labels.

### The theme

Load the library, call `window.onyx.applyChartTheme(Chart)` once, then create the charts:

```
<script src="/widget-libs/chart.js"></script>
<script>
  onyx.applyChartTheme(Chart);
  new Chart(document.getElementById("revenue"), { … });
</script>
```

The theme gives every chart the Onyx look:

- The interface font at 12px, muted ticks, at most 6 value ticks, and light horizontal grid lines. Category axes have a baseline and no vertical grid lines.
- Bars are at most 20px thick with 4px rounded ends. Lines are 2px, without point dots; a dot shows on hover.
- The legend sits at the bottom left, with small square keys and 13px text.
- Tooltips are dark, with 8px padding and rounded corners.
- The chart fills its `chart` area (`maintainAspectRatio` is off).
- Everything redraws when the user switches between light and dark mode.

### Series colors

- A dataset without colors of its own takes the next series color: `--color-series-1`, then `--color-series-2`, and so on, in order. A line dataset also gets a soft fill in its color, which shows with `fill: true`. Pie and doughnut slices take the series colors in order, with a gap in the background color between slices.
- Colors in options are CSS strings, also variables: `"var(--color-accent)"`, `"var(--color-series-3)"`.
- A series keeps its color when the data changes or is filtered: the color follows the entity, not its rank.
- To highlight one item, give the dataset an array of colors: `"var(--color-accent)"` for the item to notice and `"var(--color-series-muted)"` for the rest. Name the highlight in the title.
- Good and bad values take `--color-positive` and `--color-negative`, with a sign in the tooltip and the ticks.
- At most 8 series. Group the rest as "Other", or draw small multiples.

### Legend

- A single series has no legend: `plugins: { legend: { display: false } }`. The title and the label line name it.
- Two or more series keep the default legend at the bottom left. Its keys match the series colors.
- For a doughnut, label each slice with its share in the dataset labels, such as "Search 42%", so the legend states the values.

### Axes and numbers

- Format ticks and tooltips with the unit: `ticks: { callback: (v) => "$" + v + "k" }` on a value axis. On a category axis, the callback gets the index: return `this.getLabelForValue(v)` to change the text.
- Tooltip text: `plugins: { tooltip: { callbacks: { label: (c) => c.dataset.label + ": " + c.parsed.y.toFixed(1) + "%" } } }`. For horizontal bars, the value is `c.parsed.x`.
- Round the values in the data to the precision that matters, so tooltips and the table show clean numbers.
- Start the value axis of a bar chart at zero: `scales: { y: { beginAtZero: true } }`.
- Sort categories by value, largest first, unless they have a natural order (time, size, rank).
- One value axis per chart. Two measures with different units go in two charts.
- Short category labels: "Q1", "Jan", "EMEA". Labels do not rotate; Chart.js skips labels that would overlap. For up to 12 categories that all need a label, set `ticks: { autoSkip: false }` and shorten them.
- An axis title only when the label line does not state the unit: `title: { display: true, text: "Response time (ms)" }`.

### Size

- The `chart` area sets the height, and the canvas fills it. Set a new height on the area.
- Horizontal bars: about 32px per bar plus 48px, so 8 bars need `style="height: 304px"`.
- A line chart with many points still fits 260px. A small chart in a grid of cards fits 180–200px.

### Chart types

- **Horizontal bars.** `indexAxis: "y"`, and `scales: { x: { beginAtZero: true } }`. Sort the data before you pass it in.
- **Stacked bars.** `scales: { x: { stacked: true }, y: { stacked: true } }`. Put the largest part at the base.
- **Time series.** Write the dates as category labels, formatted as text ("Jan 5", "2026-W14", "Mar"). The Chart.js time scale needs a date adapter that the frame does not load. For long series, set `ticks: { maxTicksLimit: 8 }` on the x axis.
- **Area.** One series with `fill: true`. For several series, use lines; stacked areas hide the lower series.
- **Scatter and bubble.** Points near the edge of the plot get cut off, so pad both scales: `grace: "10%"` on each linear scale, or `layout: { padding: 12 }`. Scatter data is `{ x, y }` points; a scatter chart has no category labels, so it has no table view.
- **Target or average line.** Add a line dataset with the same value at each label: `borderDash: [6, 4]`, `borderColor: "var(--color-text-muted)"`, `borderWidth: 1.5`, `pointRadius: 0`, `fill: false`, and a label with the value, such as "Target 150".
- **Doughnut.** `cutout: "65%"`. For more than 5 parts, use a bar chart.

### Several charts

- Each chart has its own card and a canvas with a unique ID.
- Two charts side by side: a grid with `grid-template-columns: repeat(auto-fit, minmax(300px, 1fr))` and 12px gaps. They stack on narrow screens.
- A dashboard: a `grid` of stat tiles first, then the chart cards. Each tile has a `label`, a `stat` value and a muted change line.

### Accessibility

- The canvas has `role="img"` and an `aria-label` that names the chart and its key values: "Revenue by quarter: Q1 120, Q2 150, Q3 135, Q4 190".
- Lines in a chart with more than two series differ by dash pattern as well as color: `borderDash: [4, 3]` on the second, `[1, 3]` on the third.
- `sendPrompt` can drill down from a click: `onClick: (e, items) => items.length && sendPrompt("Break down " + labels[items[0].index] + " by region")`.

### Example: bars with one highlight

```html
<div class="card">
  <h3>Q4 leads the year</h3>
  <div class="label">Revenue, USD thousands</div>
  <div class="chart">
    <canvas id="revenue" role="img" aria-label="Revenue by quarter: Q1 120, Q2 150, Q3 135, Q4 190"></canvas>
  </div>
</div>
<script src="/widget-libs/chart.js"></script>
<script>
  onyx.applyChartTheme(Chart);
  const values = [120, 150, 135, 190];
  new Chart(document.getElementById("revenue"), {
    type: "bar",
    data: {
      labels: ["Q1", "Q2", "Q3", "Q4"],
      datasets: [{
        label: "Revenue",
        data: values,
        backgroundColor: values.map((v, i) => (i === 3 ? "var(--color-accent)" : "var(--color-series-muted)")),
      }],
    },
    options: {
      plugins: { legend: { display: false } },
      scales: { y: { beginAtZero: true, ticks: { callback: (v) => (v ? "$" + v + "k" : "$0") } } },
    },
  });
</script>
```

### Example: two series over time with a target

```html
<div class="card">
  <h3>Weekly active users</h3>
  <div class="label">Thousands of users, last 12 weeks</div>
  <div class="chart">
    <canvas id="users" role="img" aria-label="Weekly active users over 12 weeks: web grows from 42 to 61 thousand and passes the 55 thousand target in week 9; mobile grows from 18 to 29 thousand"></canvas>
  </div>
</div>
<script src="/widget-libs/chart.js"></script>
<script>
  onyx.applyChartTheme(Chart);
  const weeks = ["W1", "W2", "W3", "W4", "W5", "W6", "W7", "W8", "W9", "W10", "W11", "W12"];
  new Chart(document.getElementById("users"), {
    type: "line",
    data: {
      labels: weeks,
      datasets: [
        { label: "Web", data: [42, 44, 43, 47, 49, 50, 52, 54, 56, 57, 59, 61] },
        { label: "Mobile", data: [18, 19, 19, 21, 22, 22, 24, 25, 26, 27, 28, 29] },
        {
          label: "Target 55", data: weeks.map(() => 55),
          borderColor: "var(--color-text-muted)", backgroundColor: "var(--color-text-muted)",
          borderDash: [6, 4], borderWidth: 1.5, pointRadius: 0, fill: false,
        },
      ],
    },
    options: {
      interaction: { mode: "index", intersect: false },
      scales: { y: { beginAtZero: true, ticks: { callback: (v) => (v ? v + "k" : "0") } } },
    },
  });
</script>
```

### Example: horizontal bars

Eight categories with long names: horizontal bars, sorted, in a taller area.

```html
<div class="card">
  <h3>Where support time goes</h3>
  <div class="label">Hours per week, average of the last quarter</div>
  <div class="chart" style="height: 304px">
    <canvas id="support" role="img" aria-label="Support hours per week by topic: billing questions 46, login problems 38, data imports 31, permissions 24, integrations 19, notifications 12, mobile app 9, other 7"></canvas>
  </div>
</div>
<script src="/widget-libs/chart.js"></script>
<script>
  onyx.applyChartTheme(Chart);
  new Chart(document.getElementById("support"), {
    type: "bar",
    data: {
      labels: ["Billing questions", "Login problems", "Data imports", "Permissions", "Integrations", "Notifications", "Mobile app", "Other"],
      datasets: [{ label: "Hours per week", data: [46, 38, 31, 24, 19, 12, 9, 7] }],
    },
    options: {
      indexAxis: "y",
      plugins: { legend: { display: false } },
      scales: { x: { beginAtZero: true, ticks: { callback: (v) => v + " h" } } },
    },
  });
</script>
```

### Checklist

1. The form answers the question; the title states the subject or the finding.
2. The chart is in a `card` with an `h3`, a `label` unit line and a `chart` area.
3. `onyx.applyChartTheme(Chart)` runs once, after the library tag and before the first chart.
4. Every dataset has a `label`. Colors are series variables, or the accent and muted for a highlight.
5. Ticks and tooltips show units and rounded values; bar values start at zero.
6. The canvas has `role="img"` and an `aria-label` with the key values.

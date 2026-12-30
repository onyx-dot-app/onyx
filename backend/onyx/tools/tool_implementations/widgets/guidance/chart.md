## Module: chart

This module covers charts, stat tiles and dashboards. Chart.js draws standard charts on a canvas: bar, line, area, pie, doughnut, scatter, bubble and radar, with tooltips and a legend. Onyx themes it, colors the series, keeps it in step with light and dark mode, and gives each chart a table view. For custom forms with D3 (treemaps, heatmaps, small multiples), use the data_viz module.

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
| One or a few key numbers | Stat tiles: a `grid` of `tile` |
| Exact values matter most | A table in a `card` |

### The card

Each chart sits in a `card`:

1. An `h3` title that states the subject or the finding: "Revenue by quarter", "Support load peaks on Mondays".
2. A `label` line under it with the unit and the scope: "USD thousands, fiscal 2026". When the values are estimates, it says so.
3. A `chart` area that holds the canvas: a wrapper with a fixed height, 260px by default. Set another height on the area with `style="height: 320px"`; the canvas fills it. A canvas straight in a card also works, at its own `style="height"` or 260px, but the `chart` area is the normal way.

The frame puts a chart and table switch at the top right of a card that holds a chart. Keep the title short, so it leaves about 72px free at the right. The table view comes for free: it lists each category with one column per dataset, from the chart's own data. It takes the chart's area and scrolls in it, so the card keeps its height. Give every dataset a `label`, and put the unit in the label line, because the table shows plain numbers. The switch needs the canvas in the `chart` area inside the card, and 1–40 category labels.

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
- Tooltips invert the theme: a text-colored box with background-colored text.
- The chart fills its `chart` area (`maintainAspectRatio` is off).
- Everything redraws when the user switches between light and dark mode.

### Series colors

- A dataset without colors of its own takes the series color of its position: the first dataset `--color-series-1`, the second `--color-series-2`, and so on. A line dataset also gets a soft fill in its color, which shows with `fill: true`. Pie and doughnut slices take the series colors in order, with a gap in the background color between slices.
- When the user can filter or reorder the series, give each dataset its own color, such as `borderColor: "var(--color-series-3)"` and `backgroundColor: "var(--color-series-3)"`, so a series keeps its color.
- Colors in options are CSS strings, also variables.
- A single series is one color. To highlight one item, give the dataset an array of colors: `"var(--color-accent)"` for the item to notice and `"var(--color-series-muted)"` for the rest. Name the highlight in the title.
- Good and bad values take `--color-positive` and `--color-negative` by meaning, with a sign in the tooltip and the ticks.
- At most 8 series. Group the rest as "Other".

### Legend

- A bar or line chart with a single series has no legend: `plugins: { legend: { display: false } }`. The title and the label line name it.
- Two or more series keep the default legend at the bottom left. Its keys match the series colors.
- A target or average line is one more legend entry, with its value in its label.
- A doughnut keeps its legend, which matches each slice color to its label. Put each slice's share in its label, such as "Search 42%", so the legend states the values.

### Axes and numbers

- Format value ticks with the unit: `ticks: { callback: (v) => "$" + v + "k" }`.
- On a category axis, the callback gets the index. Write it as a method, so `this` is the scale: `ticks: { callback(v) { return this.getLabelForValue(v).slice(0, 3); } }`.
- Tooltips show units: `plugins: { tooltip: { callbacks: { label: (c) => c.dataset.label + ": $" + c.parsed.y + "k" } } }`. For horizontal bars, the value is `c.parsed.x`.
- Round the values in the data to the precision that matters, so tooltips and the table show clean numbers.
- Start the value axis of a bar chart at zero: `scales: { y: { beginAtZero: true } }`.
- Sort categories by value, largest first, unless they have a natural order (time, size, rank).
- One value axis per chart. Two measures with different units go in two charts.
- Short category labels: "Q1", "Jan", "EMEA". Chart.js skips labels that would overlap. For up to 12 categories that all need a label, set `ticks: { autoSkip: false }` and shorten them.
- An axis title only when the label line leaves the unit open: `title: { display: true, text: "Response time (ms)" }`.

### Size

- Horizontal bars: about 32px per bar plus 48px, so 8 bars need `style="height: 304px"` on the `chart` area.
- A line chart with many points still fits 260px. A small chart in a grid of cards fits 180–200px.

### Chart types

- **Horizontal bars.** `indexAxis: "y"`, and `scales: { x: { beginAtZero: true } }`. Sort the data before you pass it in.
- **Stacked bars.** `scales: { x: { stacked: true }, y: { stacked: true } }`. Put the largest part at the base.
- **Time series.** Category labels such as "Jan" or "W14" suit regular steps. For dates at uneven steps, use the time scale: load `<script src="/widget-libs/chartjs-adapter-date-fns.js"></script>` after the Chart.js tag, then give data points `{ x: "2026-03-01", y: 4 }` and `scales: { x: { type: "time", time: { unit: "month" } } }`. A time-scale chart has no category labels, so it has no table view. For long series, set `ticks: { maxTicksLimit: 8 }` on the x axis.
- **Area.** One series with `fill: true`. For several series, use lines; stacked areas hide the lower series.
- **Scatter and bubble.** Pad both scales, so points at the edge stay whole: `grace: "10%"` on each linear scale. A scatter chart has no category labels, so it has no table view.
- **Target or average line.** A line dataset with the same value at each label: `borderDash: [6, 4]`, `borderColor: "var(--color-text-muted)"`, `borderWidth: 1.5`, `pointRadius: 0`, `fill: false`, and a label with the value, such as "Target 55". To write a text at the end of a line, give the dataset an `endLabel`, such as `endLabel: "Target 55"`: the frame draws it at the dataset's last point.
- **Doughnut.** `cutout: "65%"`. For more than 5 parts, use a bar chart.

### Stat tiles and dashboards

- Stat tiles are markup: a `grid` of `tile` elements, each with a `label`, a `stat` value and a 13px change line in `--color-positive` or `--color-negative` by meaning, with a sign.
- A tile can hold a small static sparkline: an inline `svg` with a `polyline` that you write with its points, `fill="none"` and the series color.
- A dashboard is a `grid` of tiles first, then the chart cards. Two charts side by side sit in a grid with `grid-template-columns: repeat(auto-fit, minmax(300px, 1fr))` and 12px gaps; each has its own card and a canvas with a unique ID.

### Accessibility

- The canvas has `role="img"` and an `aria-label` that names the chart and its key values: "Revenue by quarter: Q1 120, Q2 150, Q3 135, Q4 190".
- Lines in a chart with more than two series differ by dash pattern as well as color: `borderDash: [4, 3]` on the second, `[1, 3]` on the third.
- A click can drill down: `onClick: (e, items) => items.length && sendPrompt("Break down " + labels[items[0].index] + " by region")`. Offer the same drill-down as buttons under the chart too, so the keyboard reaches it.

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
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: (c) => "Revenue: $" + c.parsed.y + "k" } },
      },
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
        { label: "Mobile", data: [18, 19, 19, 21, 22, 22, 24, 25, 26, 27, 28, 29], borderDash: [4, 3] },
        {
          label: "Target 55", data: weeks.map(() => 55),
          borderColor: "var(--color-text-muted)", backgroundColor: "var(--color-text-muted)",
          borderDash: [6, 4], borderWidth: 1.5, pointRadius: 0, fill: false,
        },
      ],
    },
    options: {
      interaction: { mode: "index", intersect: false },
      plugins: { tooltip: { callbacks: { label: (c) => c.dataset.label + ": " + c.parsed.y + "k" } } },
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
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: (c) => c.parsed.x + " hours per week" } },
      },
      scales: { x: { beginAtZero: true, ticks: { callback: (v) => v + " h" } } },
    },
  });
</script>
```

### Example: stat tiles

Markup only: each tile has its label, value, change line and a static sparkline.

```html
<style>
  .change { font-size: 13px; }
  .tile svg { width: 100%; height: 28px; margin-top: 4px; }
</style>
<div class="grid">
  <div class="tile"><span class="label">Monthly revenue</span><span class="stat">$482k</span><span class="change" style="color: var(--color-positive)">+12% vs last month</span>
    <svg viewBox="0 0 100 28" preserveAspectRatio="none" aria-hidden="true"><polyline points="0,22 20,20 40,21 60,14 80,11 100,6" fill="none" stroke="var(--color-series-1)" stroke-width="2" vector-effect="non-scaling-stroke"/></svg></div>
  <div class="tile"><span class="label">Active customers</span><span class="stat">1,284</span><span class="change" style="color: var(--color-positive)">+38 this month</span>
    <svg viewBox="0 0 100 28" preserveAspectRatio="none" aria-hidden="true"><polyline points="0,18 20,17 40,15 60,15 80,12 100,10" fill="none" stroke="var(--color-series-1)" stroke-width="2" vector-effect="non-scaling-stroke"/></svg></div>
  <div class="tile"><span class="label">Churn</span><span class="stat">2.1%</span><span class="change" style="color: var(--color-positive)">-0.4 points</span>
    <svg viewBox="0 0 100 28" preserveAspectRatio="none" aria-hidden="true"><polyline points="0,6 20,8 40,9 60,12 80,14 100,17" fill="none" stroke="var(--color-series-1)" stroke-width="2" vector-effect="non-scaling-stroke"/></svg></div>
</div>
```

### Checklist

1. The form answers the question; the title states the subject or the finding.
2. The chart is in a `card` with an `h3`, a `label` unit line and a `chart` area.
3. `onyx.applyChartTheme(Chart)` runs once, after the library tag and before the first chart.
4. Every dataset has a `label`. A single series is one color, or the accent and muted for a highlight.
5. Ticks and tooltips show units and rounded values; bar values start at zero.
6. The canvas has `role="img"` and an `aria-label` with the key values.

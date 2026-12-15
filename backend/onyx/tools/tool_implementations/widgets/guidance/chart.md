## Module: chart

Chart.js draws standard charts (bar, line, area, pie, doughnut, scatter, bubble, radar) on a canvas, with tooltips and a legend.

`window.onyx.applyChartTheme(Chart)` gives every chart the Onyx look: the interface font, muted ticks, light horizontal grid lines, no axis borders, rounded bars, thin lines without point dots, and dark tooltips. Datasets without their own colors take `--color-series-1`, `--color-series-2` and so on, and the theme and colors follow light and dark mode by themselves. Call it once, after the library loads and before the first chart.

- Put the canvas in a container with a fixed height, such as `height: 260px`. Charts fill the column width and keep that height.
- Give the chart an HTML title above the canvas: the question or measure in the title, and the unit in a muted line under it.
- A single series reads cleanly without a legend (`plugins: { legend: { display: false } }`). Several series keep the legend, which shows small round markers.
- Format ticks and tooltips with units: `ticks: { callback: (v) => "$" + v + "k" }`.
- Start the value axis of a bar chart at zero, and sort categories by value unless they have a natural order.
- To highlight one bar, give the dataset an array of colors: `--color-accent` for the bar to notice and `--color-border` for the rest. Read a variable in script with `getComputedStyle(document.documentElement).getPropertyValue("--color-accent").trim()`, and draw the chart again in `window.onyx.onThemeChange`.
- A short sentence or a visually hidden table under the chart states the key values for screen readers.

```html
<style>
  .chart { position: relative; height: 260px; margin-top: 12px; }
</style>
<h3>Quarterly revenue</h3>
<div class="label">USD thousands</div>
<div class="chart">
  <canvas id="revenue" role="img" aria-label="Revenue by quarter: Q1 120, Q2 150, Q3 135, Q4 190"></canvas>
</div>
<script src="/widget-libs/chart.js"></script>
<script>
  onyx.applyChartTheme(Chart);
  new Chart(document.getElementById("revenue"), {
    type: "bar",
    data: {
      labels: ["Q1", "Q2", "Q3", "Q4"],
      datasets: [{ label: "Revenue", data: [120, 150, 135, 190] }],
    },
    options: {
      plugins: { legend: { display: false } },
      scales: { y: { beginAtZero: true, ticks: { callback: (v) => "$" + v + "k" } } },
    },
  });
</script>
```

For a line chart with several series, list one dataset per series; each takes the next series color. Set `fill: true` on a single series for an area chart.

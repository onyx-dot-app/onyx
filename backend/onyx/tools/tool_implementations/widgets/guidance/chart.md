## Module: chart

Chart.js draws standard charts (bar, line, area, pie, doughnut, scatter, bubble, radar) on a canvas, with tooltips and a legend.

`window.onyx.applyChartTheme(Chart)` gives every chart the Onyx look: the interface font, muted ticks, at most six value ticks, light horizontal grid lines on a baseline, slim rounded bars, thin lines without point dots, a legend of small squares at the bottom left, and dark tooltips. Datasets without their own colors take `--color-series-1`, `--color-series-2` and so on; a line gets a soft fill in its color. Everything follows light and dark mode by itself. Call it once, after the library loads and before the first chart.

- A chart sits in a `card`: an `h3` title, a `label` line with the unit, then a `chart` area with the canvas. The title row stays clear on its right, and the card adds what it needs there.
- Colors are CSS strings, also inside Chart.js options: `"var(--color-accent)"`, `"var(--color-series-2)"`.
- A single series reads cleanly without a legend (`plugins: { legend: { display: false } }`). Several series keep the legend.
- Format ticks and tooltips with units: `ticks: { callback: (v) => "$" + v + "k" }`.
- Start the value axis of a bar chart at zero, and sort categories by value unless they have a natural order.
- To highlight one bar, give the dataset an array of colors: `"var(--color-accent)"` for the bar to notice and `"var(--color-series-muted)"` for the rest.
- The canvas has `role="img"` and an `aria-label` that states the key values.

```html
<div class="card">
  <h3>Quarterly revenue</h3>
  <div class="label">USD thousands</div>
  <div class="chart">
    <canvas id="revenue" role="img" aria-label="Revenue by quarter: Q1 120, Q2 150, Q3 135, Q4 190"></canvas>
  </div>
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

## Module: chart

Chart.js draws standard charts (bar, line, area, pie, doughnut, scatter, bubble, radar) on a canvas, with tooltips and a legend.

- Put the canvas in a container with a fixed height, and set `responsive: true` and `maintainAspectRatio: false`. The chart then fills the column width and keeps that height.
- A canvas cannot read CSS variables, so read the theme colors in a function and build the chart options from it. On `window.onyx.onThemeChange`, destroy the chart and build it again with the new colors.
- Give series the colors `--color-series-1`, `--color-series-2` and so on, in order. Use one color for a single series.
- Set `Chart.defaults.font.family` from `--font-sans` and `Chart.defaults.color` (labels and ticks) from `--color-text-muted`, and grid line colors from `--color-border`.
- Add a short heading in HTML above the canvas, with the unit, such as "Revenue by quarter (USD millions)".
- Hide the legend for a single series. Format ticks and tooltips with units (`callback: v => "$" + v + "M"`).
- Start the value axis of a bar chart at zero.
- Add a visually hidden data table, or a sentence under the chart, that states the key values for screen readers.

```html
<style>
  .wrap { font-family: var(--font-sans); color: var(--color-text); }
  .wrap h3 { font-size: 15px; font-weight: 600; margin: 0 0 8px; }
  .chart { position: relative; height: 300px; }
</style>
<div class="wrap">
  <h3>Revenue by quarter (USD millions)</h3>
  <div class="chart"><canvas id="c" role="img" aria-label="Revenue by quarter: Q1 12, Q2 15, Q3 14, Q4 19"></canvas></div>
</div>
<script src="/widget-libs/chart.js"></script>
<script>
  const css = (name) =>
    getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const data = { labels: ["Q1", "Q2", "Q3", "Q4"], values: [12, 15, 14, 19] };
  let chart;
  function draw() {
    if (chart) chart.destroy();
    Chart.defaults.font.family = css("--font-sans");
    Chart.defaults.color = css("--color-text-muted");
    chart = new Chart(document.getElementById("c"), {
      type: "bar",
      data: {
        labels: data.labels,
        datasets: [{ label: "Revenue", data: data.values,
          backgroundColor: css("--color-series-1"), borderRadius: 4 }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { grid: { display: false } },
          y: { beginAtZero: true, ticks: { callback: (v) => "$" + v + "M" },
               grid: { color: css("--color-border") } },
        },
      },
    });
  }
  draw();
  window.onyx.onThemeChange(draw);
</script>
```

For several series, map each dataset to the next series color, and show the legend at the top with `labels: { color: css("--color-text"), usePointStyle: true }`.

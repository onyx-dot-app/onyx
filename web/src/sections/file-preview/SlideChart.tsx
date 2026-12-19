import type { ReactNode } from "react";
import type { ChartElement } from "@/lib/filePreview/slides";
import {
  boxStyle,
  DEFAULT_BACKGROUND,
  DEFAULT_TEXT,
  fontFamily,
  px,
} from "@/sections/file-preview/slideStyle";

const CHART_MUTED = "#6B6B70";
const CHART_AXIS = "#D4D4D8";
const FALLBACK_SERIES = ["#2563EB", "#9CA3AF", "#F97316", "#16A34A"];

/** The chart's size and the places of its parts, in px. */
interface ChartFrame {
  chart: ChartElement;
  accents: string[];
  width: number;
  height: number;
  font: number;
  titleH: number;
  /** The top of the plot area. */
  top: number;
  plotH: number;
}

function chartFrame(chart: ChartElement, accents: string[]): ChartFrame {
  const width = px(chart.w);
  const height = px(chart.h);
  const font = Math.max(10, Math.min(width, height) * 0.045);
  const titleH = chart.title ? font * 2 : 0;
  const legendH = chart.legend && chart.series.length > 1 ? font * 1.8 : 0;
  const top = titleH + legendH + font * 1.6;
  const bottom = font * 2;
  const plotH = Math.max(1, height - top - bottom);
  return { chart, accents, width, height, font, titleH, top, plotH };
}

function formatValue(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

function palette(accents: string[]): string[] {
  return accents.length > 0 ? accents : FALLBACK_SERIES;
}

function seriesColor(chart: ChartElement, accents: string[], index: number) {
  const colors = palette(accents);
  return (
    chart.series[index]?.color ??
    colors[index % colors.length] ??
    FALLBACK_SERIES[0]
  );
}

/** A pie or doughnut of the first series. */
function pieNodes({
  chart,
  accents,
  width,
  height,
  font,
  titleH,
}: ChartFrame): ReactNode[] {
  const nodes: ReactNode[] = [];
  const values = (chart.series[0]?.values ?? []).map((v) =>
    Math.max(0, v ?? 0)
  );
  const total = values.reduce((sum, v) => sum + v, 0) || 1;
  const radius = Math.min(width, height - titleH) / 2 - font;
  const cx = width / 2;
  const cy = titleH + (height - titleH) / 2;
  const colors = palette(accents);
  let angle = -Math.PI / 2;
  values.forEach((value, index) => {
    const sweep = (value / total) * Math.PI * 2;
    const end = angle + sweep;
    const large = sweep > Math.PI ? 1 : 0;
    const x1 = cx + radius * Math.cos(angle);
    const y1 = cy + radius * Math.sin(angle);
    const x2 = cx + radius * Math.cos(end);
    const y2 = cy + radius * Math.sin(end);
    const color = colors[index % colors.length] ?? FALLBACK_SERIES[0];
    nodes.push(
      sweep >= Math.PI * 2 - 1e-6 ? (
        <circle key={index} cx={cx} cy={cy} r={radius} fill={color} />
      ) : (
        <path
          key={index}
          d={`M${cx},${cy} L${x1},${y1} A${radius},${radius} 0 ${large} 1 ${x2},${y2} Z`}
          fill={color}
          stroke={DEFAULT_BACKGROUND}
          strokeWidth={1}
        />
      )
    );
    if (chart.data_labels || chart.categories.length > 0) {
      const mid = angle + sweep / 2;
      const lr = radius * (chart.chart_type === "doughnut" ? 0.78 : 0.65);
      nodes.push(
        <text
          key={`l${index}`}
          x={cx + lr * Math.cos(mid)}
          y={cy + lr * Math.sin(mid)}
          fontSize={font * 0.9}
          fill={DEFAULT_BACKGROUND}
          textAnchor="middle"
          dominantBaseline="middle"
        >
          {chart.data_labels
            ? formatValue(value)
            : (chart.categories[index] ?? "")}
        </text>
      );
    }
    angle = end;
  });
  if (chart.chart_type === "doughnut")
    nodes.push(
      <circle
        key="hole"
        cx={cx}
        cy={cy}
        r={radius * 0.55}
        fill={DEFAULT_BACKGROUND}
      />
    );
  return nodes;
}

/** The plot area of a chart with axes: where each category's band goes. */
interface AxisPlot extends ChartFrame {
  max: number;
  horizontal: boolean;
  left: number;
  plotW: number;
  band: number;
}

function lineNodes(plot: AxisPlot): ReactNode[] {
  const { chart, accents, font, top, plotH, max, left, band } = plot;
  const nodes: ReactNode[] = [];
  chart.series.forEach((series, si) => {
    const color = seriesColor(chart, accents, si);
    const points = series.values
      .map((v, ci) =>
        v === null
          ? null
          : ([
              left + band * (ci + 0.5),
              top + plotH - (v / max) * plotH,
            ] as const)
      )
      .filter((p): p is readonly [number, number] => p !== null);
    const path = points.map(([x, y]) => `${x},${y}`).join(" ");
    const firstPoint = points[0];
    const lastPoint = points[points.length - 1];
    if (chart.chart_type === "area" && firstPoint && lastPoint)
      nodes.push(
        <polygon
          key={`a${si}`}
          points={`${firstPoint[0]},${top + plotH} ${path} ${lastPoint[0]},${top + plotH}`}
          fill={color}
          opacity={0.35}
        />
      );
    nodes.push(
      <polyline
        key={`s${si}`}
        points={path}
        fill="none"
        stroke={color}
        strokeWidth={Math.max(2, font * 0.18)}
      />
    );
    if (chart.data_labels)
      points.forEach(([x, y], pi) =>
        nodes.push(
          <text
            key={`v${si}-${pi}`}
            x={x}
            y={y - font * 0.6}
            fontSize={font * 0.9}
            fill={CHART_MUTED}
            textAnchor="middle"
          >
            {formatValue(series.values[pi] ?? 0)}
          </text>
        )
      );
  });
  return nodes;
}

function barNodes(plot: AxisPlot): ReactNode[] {
  const {
    chart,
    accents,
    font,
    top,
    plotH,
    max,
    horizontal,
    left,
    plotW,
    band,
  } = plot;
  const nodes: ReactNode[] = [];
  const stacked = chart.stacked;
  const seriesCount = Math.max(chart.series.length, 1);
  const groupInner = band * 0.62;
  const barSize = stacked ? groupInner : groupInner / seriesCount;
  const lastSeries = chart.series.length - 1;
  chart.categories.forEach((_, ci) => {
    let offset = 0;
    chart.series.forEach((series, si) => {
      const value = Math.max(0, series.values[ci] ?? 0);
      const length = (value / max) * (horizontal ? plotW : plotH);
      const start = band * ci + (band - groupInner) / 2;
      const along = stacked ? start : start + barSize * si;
      const gap = !stacked && seriesCount > 1 ? barSize * 0.06 : 0;
      const rect = horizontal
        ? {
            x: left + offset,
            y: top + along + gap,
            width: length,
            height: barSize - gap * 2,
          }
        : {
            x: left + along + gap,
            y: top + plotH - length - offset,
            width: barSize - gap * 2,
            height: length,
          };
      nodes.push(
        <rect
          key={`b${si}-${ci}`}
          {...rect}
          rx={Math.min(4, barSize * 0.06)}
          fill={seriesColor(chart, accents, si)}
        />
      );
      if (chart.data_labels && !stacked)
        nodes.push(
          <text
            key={`v${si}-${ci}`}
            x={
              horizontal
                ? rect.x + rect.width + font * 0.4
                : rect.x + rect.width / 2
            }
            y={horizontal ? rect.y + rect.height / 2 : rect.y - font * 0.5}
            fontSize={font * 1.1}
            fontWeight={si === lastSeries ? 600 : 400}
            fill={si === lastSeries ? DEFAULT_TEXT : CHART_MUTED}
            textAnchor={horizontal ? "start" : "middle"}
            dominantBaseline={horizontal ? "middle" : "auto"}
          >
            {formatValue(value)}
          </text>
        );
      if (stacked) offset += length;
    });
  });
  return nodes;
}

/** A column, bar, line or area chart: the axis, category labels and data. */
function axisNodes(frame: ChartFrame): ReactNode[] {
  const { chart, width, font, top, plotH } = frame;
  const categories = chart.categories;
  const count = Math.max(categories.length, 1);
  const sums = categories.map((_, ci) =>
    chart.series.reduce((sum, s) => sum + Math.max(0, s.values[ci] ?? 0), 0)
  );
  const all = chart.series.flatMap((s) =>
    s.values.filter((v): v is number => v !== null)
  );
  const max = Math.max(...(chart.stacked ? sums : all), 0) * 1.1 || 1;
  const horizontal = chart.chart_type === "bar";
  const left = horizontal ? font * 6 : font;
  const plotW = Math.max(1, width - left - font);
  const band = (horizontal ? plotH : plotW) / count;
  const plot: AxisPlot = { ...frame, max, horizontal, left, plotW, band };

  const nodes: ReactNode[] = [
    <line
      key="axis"
      x1={left}
      y1={horizontal ? top : top + plotH}
      x2={horizontal ? left : left + plotW}
      y2={top + plotH}
      stroke={CHART_AXIS}
      strokeWidth={1.5}
    />,
  ];
  categories.forEach((category, ci) => {
    nodes.push(
      <text
        key={`c${ci}`}
        x={horizontal ? left - font * 0.5 : left + band * (ci + 0.5)}
        y={horizontal ? top + band * (ci + 0.5) : top + plotH + font * 1.3}
        fontSize={font}
        fill={CHART_MUTED}
        textAnchor={horizontal ? "end" : "middle"}
        dominantBaseline={horizontal ? "middle" : "auto"}
      >
        {category}
      </text>
    );
  });
  const isLine = chart.chart_type === "line" || chart.chart_type === "area";
  return [...nodes, ...(isLine ? lineNodes(plot) : barNodes(plot))];
}

/** The series names, right-aligned above the plot. */
function legendNodes({
  chart,
  accents,
  width,
  font,
  titleH,
}: ChartFrame): ReactNode[] {
  const nodes: ReactNode[] = [];
  let x = width - font;
  [...chart.series].reverse().forEach((series, ri) => {
    const si = chart.series.length - 1 - ri;
    const labelW = series.name.length * font * 0.55;
    x -= labelW;
    nodes.push(
      <text
        key={`ln${si}`}
        x={x}
        y={titleH + font}
        fontSize={font * 0.9}
        fill={CHART_MUTED}
        dominantBaseline="middle"
      >
        {series.name}
      </text>,
      <rect
        key={`lk${si}`}
        x={x - font * 1.1}
        y={titleH + font * 0.6}
        width={font * 0.8}
        height={font * 0.8}
        rx={2}
        fill={seriesColor(chart, accents, si)}
      />
    );
    x -= font * 2.2;
  });
  return nodes;
}

interface SlideChartProps {
  chart: ChartElement;
  /** The deck's theme colors, for series with no own color. */
  accents: string[];
}

/** A slide's chart, drawn as SVG from its data. */
export default function SlideChart({ chart, accents }: SlideChartProps) {
  const frame = chartFrame(chart, accents);
  const { width, height, font } = frame;
  const isPie = chart.chart_type === "pie" || chart.chart_type === "doughnut";
  return (
    <svg
      style={{ ...boxStyle(chart), overflow: "visible" }}
      viewBox={`0 0 ${width} ${height}`}
      fontFamily={fontFamily(null)}
      aria-hidden
    >
      {isPie ? pieNodes(frame) : axisNodes(frame)}
      {chart.legend && chart.series.length > 1 && legendNodes(frame)}
      {chart.title && (
        <text
          key="title"
          x={width / 2}
          y={font * 1.2}
          fontSize={font * 1.3}
          fontWeight={600}
          fill={DEFAULT_TEXT}
          textAnchor="middle"
        >
          {chart.title}
        </text>
      )}
    </svg>
  );
}

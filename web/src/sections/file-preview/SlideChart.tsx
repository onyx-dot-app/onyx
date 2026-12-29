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
  /** 0 with no legend. */
  legendH: number;
  /** The top of the plot area. */
  top: number;
  plotH: number;
}

function isPie(chart: ChartElement): boolean {
  return chart.chart_type === "pie" || chart.chart_type === "doughnut";
}

function chartFrame(chart: ChartElement, accents: string[]): ChartFrame {
  const width = px(chart.w);
  const height = px(chart.h);
  const font = Math.max(10, Math.min(width, height) * 0.045);
  const titleH = chart.title ? font * 2 : 0;
  const legendH = chart.legend ? font * 1.8 : 0;
  const top = titleH + legendH + font * 1.6;
  const bottom = font * 2;
  const plotH = Math.max(1, height - top - bottom);
  return {
    chart,
    accents,
    width,
    height,
    font,
    titleH,
    legendH,
    top,
    plotH,
  };
}

/** The value to 10 digits, which drops the noise of binary fractions. */
function formatValue(value: number): string {
  return String(
    Number.isInteger(value) ? value : Number(value.toPrecision(10))
  );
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

/** The color of a pie's slice, one for each category. */
function sliceColor(accents: string[], index: number) {
  const colors = palette(accents);
  return colors[index % colors.length] ?? FALLBACK_SERIES[0];
}

/** A pie or doughnut of the first series. */
function pieNodes({
  chart,
  accents,
  width,
  height,
  font,
  titleH,
  legendH,
}: ChartFrame): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pieTop = titleH + legendH;
  const values = (chart.series[0]?.values ?? []).map((v) =>
    Math.max(0, v ?? 0)
  );
  const total = values.reduce((sum, v) => sum + v, 0) || 1;
  const radius = Math.min(width, height - pieTop) / 2 - font;
  const cx = width / 2;
  const cy = pieTop + (height - pieTop) / 2;
  let angle = -Math.PI / 2;
  values.forEach((value, index) => {
    const sweep = (value / total) * Math.PI * 2;
    const end = angle + sweep;
    const large = sweep > Math.PI ? 1 : 0;
    const x1 = cx + radius * Math.cos(angle);
    const y1 = cy + radius * Math.sin(angle);
    const x2 = cx + radius * Math.cos(end);
    const y2 = cy + radius * Math.sin(end);
    const color = sliceColor(accents, index);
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
    // A blank cell has no slice to name.
    const isBlank = (chart.series[0]?.values[index] ?? null) === null;
    if (!isBlank && chart.data_labels) {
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
          {formatValue(value)}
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
  /** The value range of the value axis; it always holds 0. */
  min: number;
  max: number;
  horizontal: boolean;
  left: number;
  plotW: number;
  band: number;
}

interface LinePoint {
  /** The series' own value; null for a blank cell. */
  value: number | null;
  /** Where the point goes on the value axis, and where its area starts. */
  at: number;
  base: number;
}

/**
 * The points of each series of a line or area chart, null for a gap. A
 * stacked series starts at the total of the series before it. A stacked area
 * takes a blank cell as 0, so the areas above it have no hole.
 */
function linePoints(chart: ChartElement): (LinePoint | null)[][] {
  const fillsBlanks = chart.stacked && chart.chart_type === "area";
  const totals: number[] = [];
  return chart.series.map((series) =>
    series.values.map((value, ci) => {
      if (value === null && !fillsBlanks) return null;
      const base = chart.stacked ? (totals[ci] ?? 0) : 0;
      const at = base + (value ?? 0);
      totals[ci] = at;
      return { value, at, base };
    })
  );
}

/** The points between gaps, so nothing draws across a blank cell. */
function runsOf<Point>(points: (Point | null)[]): Point[][] {
  const runs: Point[][] = [];
  points.forEach((point, index) => {
    if (point === null) return;
    const run = index > 0 && points[index - 1] !== null ? runs.at(-1) : null;
    if (run) run.push(point);
    else runs.push([point]);
  });
  return runs;
}

function lineNodes(plot: AxisPlot): ReactNode[] {
  const { chart, accents, font, top, plotH, min, max, left, band } = plot;
  const nodes: ReactNode[] = [];
  const yOf = (v: number) => top + plotH - ((v - min) / (max - min)) * plotH;
  linePoints(chart).forEach((series, si) => {
    const color = seriesColor(chart, accents, si);
    const runs = runsOf(
      series.map(
        (point, ci) =>
          point && {
            x: left + band * (ci + 0.5),
            y: yOf(point.at),
            baseY: yOf(point.base),
            v: point.value,
          }
      )
    );
    runs.forEach((points, ri) => {
      const path = points.map(({ x, y }) => `${x},${y}`).join(" ");
      const [onlyPoint] = points.length === 1 ? points : [];
      if (chart.chart_type === "area") {
        const lower = points.map(({ x, baseY }) => `${x},${baseY}`).reverse();
        nodes.push(
          <polygon
            key={`a${si}-${ri}`}
            points={`${path} ${lower.join(" ")}`}
            fill={color}
            opacity={0.35}
          />
        );
      }
      // A line through one point draws nothing.
      nodes.push(
        onlyPoint ? (
          <circle
            key={`p${si}-${ri}`}
            cx={onlyPoint.x}
            cy={onlyPoint.y}
            r={Math.max(3, font * 0.3)}
            fill={color}
          />
        ) : (
          <polyline
            key={`s${si}-${ri}`}
            points={path}
            fill="none"
            stroke={color}
            strokeWidth={Math.max(2, font * 0.18)}
          />
        )
      );
    });
    if (chart.data_labels)
      runs.flat().forEach(({ x, y, v }, pi) => {
        if (v === null) return;
        nodes.push(
          <text
            key={`v${si}-${pi}`}
            x={x}
            y={y - font * 0.6}
            fontSize={font * 0.9}
            fill={CHART_MUTED}
            textAnchor="middle"
          >
            {formatValue(v)}
          </text>
        );
      });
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
    min,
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
  const extent = horizontal ? plotW : plotH;
  const scale = extent / (max - min);
  // The distance of the zero line from the plot's left or bottom edge.
  const zero = -min * scale;
  chart.categories.forEach((_, ci) => {
    // Positive values stack up from zero, negative values stack down.
    let above = 0;
    let below = 0;
    chart.series.forEach((series, si) => {
      const value = series.values[ci] ?? null;
      if (value === null) return;
      const length = Math.abs(value) * scale;
      const base = !stacked ? 0 : value < 0 ? below : above;
      // The bar's low end, as a distance from the plot's left or bottom edge.
      const low = zero + (value < 0 ? -base - length : base);
      const start = band * ci + (band - groupInner) / 2;
      const along = stacked ? start : start + barSize * si;
      const gap = !stacked && seriesCount > 1 ? barSize * 0.06 : 0;
      const rect = horizontal
        ? {
            x: left + low,
            y: top + along + gap,
            width: length,
            height: barSize - gap * 2,
          }
        : {
            x: left + along + gap,
            y: top + plotH - low - length,
            width: barSize - gap * 2,
            height: length,
          };
      const negative = value < 0;
      nodes.push(
        <rect
          key={`b${si}-${ci}`}
          {...rect}
          rx={Math.min(4, barSize * 0.06)}
          fill={seriesColor(chart, accents, si)}
        />
      );
      if (chart.data_labels && stacked)
        nodes.push(
          <text
            key={`v${si}-${ci}`}
            x={rect.x + rect.width / 2}
            y={rect.y + rect.height / 2}
            fontSize={font * 0.9}
            fill={DEFAULT_BACKGROUND}
            textAnchor="middle"
            dominantBaseline="middle"
          >
            {formatValue(value)}
          </text>
        );
      else if (chart.data_labels)
        nodes.push(
          <text
            key={`v${si}-${ci}`}
            x={
              !horizontal
                ? rect.x + rect.width / 2
                : negative
                  ? rect.x - font * 0.4
                  : rect.x + rect.width + font * 0.4
            }
            y={
              horizontal
                ? rect.y + rect.height / 2
                : negative
                  ? rect.y + rect.height + font * 1.1
                  : rect.y - font * 0.5
            }
            fontSize={font * 1.1}
            fontWeight={si === lastSeries ? 600 : 400}
            fill={si === lastSeries ? DEFAULT_TEXT : CHART_MUTED}
            textAnchor={!horizontal ? "middle" : negative ? "end" : "start"}
            dominantBaseline={horizontal ? "middle" : "auto"}
          >
            {formatValue(value)}
          </text>
        );
      if (negative) below += length;
      else above += length;
    });
  });
  return nodes;
}

/** Round values between `min` and `max`, at most six, for the value axis. */
function axisTicks(min: number, max: number): number[] {
  const rough = (max - min) / 5;
  const unit = 10 ** Math.floor(Math.log10(rough));
  const step = unit * ([1, 2, 5].find((size) => size * unit >= rough) ?? 10);
  const first = Math.ceil(min / step);
  const count = Math.floor(max / step) - first + 1;
  return Array.from({ length: count }, (_, index) => (first + index) * step);
}

/** A column, bar, line or area chart: the axis, category labels and data. */
function axisNodes(frame: ChartFrame): ReactNode[] {
  const { chart, width, font, top, plotH } = frame;
  const categories = chart.categories;
  const count = Math.max(categories.length, 1);
  const isLine = chart.chart_type === "line" || chart.chart_type === "area";
  const stacked = chart.stacked && !isLine;
  const sumOf = (ci: number, negative: boolean) =>
    chart.series.reduce((sum, s) => {
      const v = s.values[ci] ?? 0;
      return v < 0 === negative ? sum + v : sum;
    }, 0);
  const extremes = stacked
    ? categories.flatMap((_, ci) => [sumOf(ci, false), sumOf(ci, true)])
    : isLine
      ? linePoints(chart).flatMap((points) => points.map((p) => p?.at ?? 0))
      : chart.series.flatMap((s) => s.values.map((v) => v ?? 0));
  // Not `Math.min(...extremes)`: a large chart has too many arguments.
  const min = extremes.reduce((low, v) => Math.min(low, v), 0) * 1.1;
  const max =
    extremes.reduce((high, v) => Math.max(high, v), 0) * 1.1 ||
    (min < 0 ? 0 : 1);
  const horizontal = chart.chart_type === "bar";
  // The data labels give the values already.
  const ticks = chart.data_labels ? [] : axisTicks(min, max);
  const tickChars = ticks.reduce(
    (most, tick) => Math.max(most, formatValue(tick).length),
    0
  );
  const left = horizontal ? font * 6 : font + tickChars * font * 0.6;
  const plotW = Math.max(1, width - left - font);
  const band = (horizontal ? plotH : plotW) / count;
  const plot: AxisPlot = { ...frame, min, max, horizontal, left, plotW, band };
  // The zero line: the value axis meets it.
  const zero = (-min / (max - min)) * (horizontal ? plotW : plotH);

  const nodes: ReactNode[] = [
    <line
      key="axis"
      x1={horizontal ? left + zero : left}
      y1={horizontal ? top : top + plotH - zero}
      x2={horizontal ? left + zero : left + plotW}
      y2={horizontal ? top + plotH : top + plotH - zero}
      stroke={CHART_AXIS}
      strokeWidth={1.5}
    />,
  ];
  ticks.forEach((tick, ti) => {
    const along = ((tick - min) / (max - min)) * (horizontal ? plotW : plotH);
    nodes.push(
      <text
        key={`t${ti}`}
        x={horizontal ? left + along : left - font * 0.4}
        y={horizontal ? top + plotH + font * 1.3 : top + plotH - along}
        fontSize={font * 0.9}
        fill={CHART_MUTED}
        textAnchor={horizontal ? "middle" : "end"}
        dominantBaseline={horizontal ? "auto" : "middle"}
      >
        {formatValue(tick)}
      </text>
    );
  });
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
  return [...nodes, ...(isLine ? lineNodes(plot) : barNodes(plot))];
}

/** The names of the series, or of a pie's slices, right-aligned above the
 * plot. Small enough to fit on one line. */
function legendNodes({
  chart,
  accents,
  width,
  font,
  titleH,
}: ChartFrame): ReactNode[] {
  const entries = isPie(chart)
    ? chart.categories.map((name, index) => ({
        name,
        color: sliceColor(accents, index),
      }))
    : chart.series.map(({ name }, index) => ({
        name,
        color: seriesColor(chart, accents, index),
      }));
  // An entry's text and its key, in font sizes.
  const lineW = entries.reduce((sum, e) => sum + e.name.length * 0.55 + 2.2, 0);
  const size = Math.min(font, (width - font * 2) / Math.max(lineW, 1));
  const y = titleH + font;
  const nodes: ReactNode[] = [];
  let x = width - font;
  entries.reverse().forEach(({ name, color }, index) => {
    x -= name.length * size * 0.55;
    nodes.push(
      <text
        key={`ln${index}`}
        x={x}
        y={y}
        fontSize={size * 0.9}
        fill={CHART_MUTED}
        dominantBaseline="middle"
      >
        {name}
      </text>,
      <rect
        key={`lk${index}`}
        x={x - size * 1.1}
        y={y - size * 0.4}
        width={size * 0.8}
        height={size * 0.8}
        rx={2}
        fill={color}
      />
    );
    x -= size * 2.2;
  });
  return nodes;
}

const MAX_DESCRIPTION_CHARACTERS = 2000;

/** The chart's title and values as text, for a screen reader. */
function chartDescription(chart: ChartElement): string {
  const series = chart.series.map(({ name, values }) => {
    const points = values.flatMap((value, ci) =>
      value === null
        ? []
        : [`${chart.categories[ci] ?? ""} ${formatValue(value)}`.trim()]
    );
    return [name, points.join(", ")].filter(Boolean).join(": ");
  });
  return [chart.title, ...series]
    .filter(Boolean)
    .join(". ")
    .slice(0, MAX_DESCRIPTION_CHARACTERS);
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
  const description = chartDescription(chart);
  return (
    <svg
      style={{ ...boxStyle(chart), overflow: "visible" }}
      viewBox={`0 0 ${width} ${height}`}
      fontFamily={fontFamily(null)}
      role={description ? "img" : undefined}
      aria-label={description || undefined}
      aria-hidden={!description}
    >
      {isPie(chart) ? pieNodes(frame) : axisNodes(frame)}
      {frame.legendH > 0 && legendNodes(frame)}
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

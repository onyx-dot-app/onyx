import { ANSWER_CATEGORY_TOKENS } from "@onyx-ai/shared/widgets";
import type { layoutSeries, Series } from "@onyx-ai/dil/analysis";

export const palette = ANSWER_CATEGORY_TOKENS.map((name) => `var(--${name})`);

type Layer = NonNullable<ReturnType<typeof layoutSeries>>["layers"][number] & {
  /** The position of a value on the axis of the layer. */
  y: (value: number) => number;
};
type Position = (index: number) => number;

export function isBar({ kind }: Pick<Series, "kind">) {
  return kind === "column" || kind === "stack" || kind === "waterfall";
}

interface BarsProps {
  layer: Layer;
  x: Position;
  adjacent?: boolean;
  /** The width for the bars of one label, which `places` bars share. */
  band: number;
  position: number;
  places: number;
}
export function Bars({
  layer: s,
  x,
  adjacent,
  band,
  position,
  places,
}: BarsProps) {
  const y = s.y;
  const w = band / places;
  return (
    <g fill={palette[s.index]} opacity={0.74}>
      {s.points.map(
        (p, i) =>
          p && (
            <rect
              key={i}
              x={x(i) - band / 2 + position * w}
              y={Math.min(y(p.end), y(p.base))}
              width={
                adjacent
                  ? Math.max(1, w - 1)
                  : s.kind === "stack"
                    ? w
                    : w * 0.97
              }
              height={Math.abs(y(p.end) - y(p.base))}
              shapeRendering="crispEdges"
              fill={
                s.kind !== "waterfall" || ("total" in p && p.total)
                  ? undefined
                  : p.end >= p.base
                    ? "var(--theme-green-05)"
                    : "var(--status-error-05)"
              }
            />
          )
      )}
    </g>
  );
}

interface LineProps {
  layer: Layer;
  x: Position;
  current: number | null;
}
/** A line, an area or points. */
export function Line({ layer: s, x, current }: LineProps) {
  const color = palette[s.index];
  const y = s.y;
  let path = "",
    fill = "",
    start = 0;
  s.points.forEach((p, i) => {
    if (!p) return;
    if (!s.points[i - 1]) {
      start = i;
      fill += "M" + x(i) + " " + y(0);
    }
    const xy = x(i) + " " + y(p.end);
    path += (start === i ? "M" : "L") + xy;
    fill += "L" + xy;
    if (!s.points[i + 1]) fill += "L" + x(i) + " " + y(0) + "Z";
  });
  return (
    <g>
      {s.kind === "area" && <path d={fill} fill={color} fillOpacity={0.1} />}
      {s.kind !== "dot" && (
        <path
          fill="none"
          stroke={color}
          strokeWidth={2.25}
          strokeLinejoin="round"
          d={path}
        />
      )}
      {s.points.map(
        (p, i) =>
          p &&
          (s.points.length <= 18 ||
            s.kind === "dot" ||
            i === current ||
            (!s.points[i - 1] && !s.points[i + 1])) && (
            <circle
              key={i}
              cx={x(i)}
              cy={y(p.end)}
              r={s.kind === "dot" ? 5 : current === i ? 4 : 3}
              stroke={color}
              strokeWidth={2}
              fill={s.kind === "dot" ? color : "var(--background-neutral-00)"}
            />
          )
      )}
    </g>
  );
}

interface ShortLabelProps {
  text: string;
  limit: number;
}
/** The content of an SVG label. A cut label has its full text on hover. */
export function ShortLabel({ text, limit }: ShortLabelProps) {
  if (text.length <= limit) return text;
  return (
    <>
      <title>{text}</title>
      {text.slice(0, limit - 1) + "…"}
    </>
  );
}

interface AxisLabelsProps {
  axis: string[];
  x: Position;
  left: number;
  end: number;
  centered: boolean;
  /** The labels are numbers, so the space between them differs. */
  numeric: boolean;
}
/** As many labels as fit, always with the first and the last one. */
export function AxisLabels({
  axis,
  x,
  left,
  end,
  centered,
  numeric,
}: AxisLabelsProps) {
  const n = axis.length;
  const space = Math.max(1, end - left);
  const longest = Math.max(...axis.map((a) => a.length));
  const width = Math.max(36, Math.min(110, longest * 7 + 12));
  const most = Math.min(n, Math.max(2, Math.floor(space / width)));
  let shown = Array.from({ length: most }, (_, j) =>
    most === 1 ? 0 : Math.round((j * (n - 1)) / (most - 1))
  );
  if (numeric) {
    // The first label starts at its point and the last one ends there, so a
    // label next to them needs half a width more.
    const last = x(n - 1);
    let free = x(0) + 1.5 * width;
    shown = axis.flatMap((_, i) => {
      if (i === 0) return [0];
      if (i === n - 1) return last - x(0) >= 2 * width ? [i] : [];
      if (x(i) < free || x(i) > last - 1.5 * width) return [];
      free = x(i) + width;
      return [i];
    });
  }
  const count = shown.length;
  const limit = Math.max(
    3,
    Math.floor(numeric ? width / 7 : space / count / 7)
  );
  return (
    <>
      {shown.map((i, j) => {
        const s = axis[i] ?? "";
        return (
          <text
            key={i}
            x={Math.min(end, Math.max(left, x(i)))}
            textAnchor={
              centered
                ? "middle"
                : j === 0
                  ? "start"
                  : j === count - 1
                    ? "end"
                    : "middle"
            }
            y={231}
            fill="var(--text-03)"
          >
            <ShortLabel text={s} limit={limit} />
          </text>
        );
      })}
    </>
  );
}

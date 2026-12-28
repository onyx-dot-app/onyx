import { useRef, useState, useEffect, useMemo } from "react";
import { useLocale } from "next-intl";
import { layoutSeries, type Series } from "@onyx-ai/dil/analysis";

export const palette = [
  "var(--theme-blue-05)",
  "var(--theme-purple-05)",
  "var(--theme-green-05)",
  "var(--theme-amber-05)",
  "var(--theme-magenta-05)",
  "var(--text-03)",
];
interface PlotProps {
  series: Series[];
  axis: string[];
  title: string;
  unit: string;
  rightUnit?: string;
  adjacent?: boolean;
  extent?: number[];
  target?: { label: string; value: number };
  format: (n: number) => string;
  formatRight: (n: number) => string;
  onZoom: (a: number, b: number) => void;
}
const top = 15,
  bottom = 209;
function tickLabels(
  locale: string,
  unit: string,
  ticks: number[],
  format: (n: number) => string
) {
  const compact = new Intl.NumberFormat(locale, {
    notation: "compact",
    maximumSignificantDigits: 4,
    ...(unit === "usd"
      ? { style: "currency", currency: "USD" }
      : unit === "percent"
        ? { style: "percent" }
        : {}),
  });
  const labels = ticks.map((v) =>
    compact.format(unit === "percent" ? v / 100 : v)
  );
  return new Set(labels).size === ticks.length ? labels : ticks.map(format);
}
export function Plot({
  series,
  axis,
  title,
  unit,
  rightUnit,
  adjacent,
  extent,
  target,
  format,
  formatRight,
  onZoom,
}: PlotProps) {
  const locale = useLocale();
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  const [active, setActive] = useState<number | null>(null);
  const [anchor, setAnchor] = useState<number | null>(null);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const observer = new ResizeObserver(() => setWidth(el.clientWidth));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const layout = useMemo(
    () =>
      layoutSeries(
        series.filter((s) => !s.right),
        target?.value,
        extent
      ),
    [series, target?.value, extent]
  );
  const rightLayout = useMemo(
    () =>
      series.some((s) => s.right)
        ? layoutSeries(series.filter((s) => s.right))
        : undefined,
    [series]
  );
  if (!layout || rightLayout === null)
    return (
      <div>
        {title} {format(NaN)}
      </div>
    );
  const { ticks, min, max } = layout;
  const labels = tickLabels(locale, unit, ticks, format);
  const rightLabels = rightLayout
    ? tickLabels(locale, rightUnit ?? unit, rightLayout.ticks, formatRight)
    : [];
  const left = 8 + Math.max(...labels.map((l) => l.length)) * 7;
  const pad = rightLabels.length
    ? 16 + Math.max(...rightLabels.map((l) => l.length)) * 7
    : 10;
  const end = width - pad;
  const n = axis.length;
  const bars = series.filter(
    (s) => s.kind === "column" || s.kind === "stack" || s.kind === "waterfall"
  );
  const space = Math.max(1, end - left);
  const positions = axis.map((a) => (a.trim() ? Number(a) : NaN));
  // Points-only charts with numeric labels use a numeric x scale.
  const numeric =
    n > 1 &&
    !bars.length &&
    series.some((s) => s.kind === "dot") &&
    positions.every(Number.isFinite);
  const low = Math.min(...positions),
    high = Math.max(...positions);
  const centered =
    bars.length > 0 ||
    n === 1 ||
    (!numeric && series.every((s) => s.kind === "dot"));
  const step = space / (centered ? n : n - 1);
  const x = (i: number) =>
    numeric && high > low
      ? left + (((positions[i] ?? low) - low) / (high - low)) * space
      : left + step * (i + (centered ? 0.5 : 0));
  const scale = (lo: number, hi: number) => (v: number) =>
    bottom - ((v - lo) / (hi - lo)) * (bottom - top);
  const y = scale(min, max);
  const yRight = rightLayout ? scale(rightLayout.min, rightLayout.max) : y;
  const layers = [
    ...layout.layers.map((s) => ({ ...s, y })),
    ...(rightLayout?.layers ?? []).map((s) => ({ ...s, y: yRight })),
  ];
  const barCount = bars[0]?.kind === "stack" ? 1 : bars.length;
  const nearest = (px: number) =>
    axis.reduce(
      (best, _, i) => (Math.abs(x(i) - px) < Math.abs(x(best) - px) ? i : best),
      0
    );
  const band = adjacent ? step : Math.min(60 * barCount, step * 0.72);
  const indexAt = (clientX: number) =>
    numeric
      ? nearest(clientX - (box.current?.getBoundingClientRect().left ?? 0))
      : Math.max(
          0,
          Math.min(
            n - 1,
            Math.round(
              (clientX -
                (box.current?.getBoundingClientRect().left ?? 0) -
                x(0)) /
                step
            )
          )
        );
  const capacity = Math.min(
    n,
    Math.max(
      2,
      Math.floor(
        space /
          Math.max(
            36,
            Math.min(110, Math.max(...axis.map((a) => a.length)) * 7 + 12)
          )
      )
    )
  );
  const count = capacity;
  const current = active !== null && active < n ? active : null;
  const span = anchor !== null && current !== null && anchor !== current;
  return (
    <div className="analysis-plot font-secondary-body" ref={box}>
      <svg
        width="100%"
        height="240"
        role="slider"
        tabIndex={0}
        aria-label={title}
        aria-valuemin={1}
        aria-valuemax={n}
        aria-valuenow={(current ?? 0) + 1}
        aria-valuetext={[
          axis[current ?? 0],
          ...series.map(
            (s) =>
              s.label +
              " " +
              (s.right ? formatRight : format)(s.values[current ?? 0] ?? NaN)
          ),
        ].join(", ")}
        onFocus={() => setActive((i) => i ?? 0)}
        onBlur={() => {
          setActive(null);
          setAnchor(null);
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            setActive(null);
            setAnchor(null);
            return;
          }
          if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key))
            return;
          e.preventDefault();
          const i = current ?? 0;
          if (e.shiftKey) setAnchor(anchor ?? i);
          else setAnchor(null);
          setActive(
            e.key === "Home"
              ? 0
              : e.key === "End"
                ? n - 1
                : Math.max(
                    0,
                    Math.min(n - 1, i + (e.key === "ArrowLeft" ? -1 : 1))
                  )
          );
        }}
        onKeyUp={(e) => {
          if (
            e.key === "Shift" &&
            span &&
            anchor !== null &&
            current !== null
          ) {
            onZoom(anchor, current);
            setAnchor(null);
            setActive(null);
          }
        }}
        onPointerMove={(e) => setActive(indexAt(e.clientX))}
        onPointerLeave={() => {
          if (anchor === null) setActive(null);
        }}
        onPointerDown={(e) => {
          const i = indexAt(e.clientX);
          e.currentTarget.setPointerCapture(e.pointerId);
          setAnchor(i);
          setActive(i);
        }}
        onPointerCancel={() => {
          setAnchor(null);
          setActive(null);
        }}
        onPointerUp={(e) => {
          const i = indexAt(e.clientX);
          if (anchor !== null && anchor !== i) {
            onZoom(anchor, i);
            setActive(null);
          }
          setAnchor(null);
        }}
      >
        {ticks.map((v, i) => (
          <g key={i}>
            <line
              x1={left}
              x2={end}
              y1={y(v)}
              y2={y(v)}
              stroke={v === 0 ? "var(--border-03)" : "var(--border-01)"}
              strokeDasharray={v === 0 ? undefined : "3 4"}
            />
            <text
              x={left - 8}
              y={y(v) + 4}
              textAnchor="end"
              fill="var(--text-03)"
            >
              {labels[i]}
            </text>
          </g>
        ))}
        {rightLayout?.ticks.map((v, i) => (
          <text
            key={"r" + i}
            x={end + 8}
            y={yRight(v) + 4}
            textAnchor="start"
            fill="var(--text-03)"
          >
            {rightLabels[i]}
          </text>
        ))}
        {Array.from({ length: count }, (_, j) => {
          const i = count === 1 ? 0 : Math.round((j * (n - 1)) / (count - 1));
          const s = axis[i] ?? "";
          const limit = Math.max(3, Math.floor(space / count / 7));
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
              {s.length > limit ? s.slice(0, limit - 1) + "…" : s}
            </text>
          );
        })}
        {layers.map((s) => {
          const color = palette[s.index];
          const y = s.y;
          if (
            s.kind === "stack" ||
            s.kind === "column" ||
            s.kind === "waterfall"
          ) {
            const position =
              s.kind === "stack"
                ? 0
                : bars.findIndex((b) => b.index === s.index);
            const w = band / barCount;
            return (
              <g key={s.index} fill={color} opacity={0.74}>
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
            <g key={s.index}>
              {s.kind === "area" && (
                <path d={fill} fill={color} fillOpacity={0.1} />
              )}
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
                  (n <= 18 ||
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
                      fill={
                        s.kind === "dot"
                          ? color
                          : "var(--background-neutral-00)"
                      }
                    />
                  )
              )}
            </g>
          );
        })}
        {target && (
          <line
            x1={left}
            x2={end}
            y1={y(target.value)}
            y2={y(target.value)}
            stroke="var(--text-04)"
            strokeDasharray="6 4"
            strokeWidth={1.5}
          />
        )}
        {current !== null && (
          <line
            x1={x(current)}
            x2={x(current)}
            y1={top}
            y2={bottom}
            stroke="var(--border-03)"
          />
        )}
        {span && current !== null && anchor !== null && (
          <rect
            x={x(Math.min(current, anchor))}
            width={Math.abs(current - anchor) * step}
            y={top}
            height={bottom - top}
            fill="var(--theme-blue-05)"
            opacity={0.13}
          />
        )}
      </svg>
      {current !== null && !span && (
        <div
          className="answer-chart-tip"
          style={
            x(current) > width / 2
              ? { right: width - x(current) + 8 }
              : { left: x(current) + 8 }
          }
        >
          <strong>{axis[current]}</strong>
          {series.map((s) => (
            <div key={s.index}>
              <span>
                <i style={{ background: palette[s.index] }} />
                {s.label}
              </span>
              <strong>
                {(s.right ? formatRight : format)(s.values[current] ?? NaN)}
              </strong>
            </div>
          ))}
          {target && (
            <div>
              <span>{target.label}</span>
              <strong>{format(target.value)}</strong>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

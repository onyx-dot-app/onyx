import { useRef, useState, useEffect, useMemo, type PointerEvent } from "react";
import { useLocale } from "next-intl";
import { layoutSeries, type Series } from "@onyx-ai/dil/analysis";
import { AxisLabels, Bars, isBar, Line, palette } from "./plotMarks";

interface PlotProps {
  series: Series[];
  axis: string[];
  title: string;
  unit: string;
  rightUnit?: string;
  adjacent?: boolean;
  /** The labels are numbers that place the points on the x axis. */
  numeric: boolean;
  extent?: number[];
  target?: { label: string; value: number };
  format: (n: number) => string;
  formatSeries: (series: Series, n: number) => string;
  onZoom: (a: number, b: number) => void;
}
const top = 15,
  bottom = 209;
function tickLabels(locale: string, unit: string, ticks: number[]) {
  const labels = (options: Intl.NumberFormatOptions) => {
    const number = new Intl.NumberFormat(locale, {
      ...options,
      ...(unit === "usd"
        ? { style: "currency", currency: "USD" }
        : unit === "percent"
          ? { style: "percent" }
          : {}),
    });
    return ticks.map((v) => number.format(unit === "percent" ? v / 100 : v));
  };
  const compact = labels({ notation: "compact", maximumSignificantDigits: 4 });
  if (new Set(compact).size === ticks.length) return compact;
  // Enough decimals for the step between two ticks, which is 1, 2, 2.5 or 5
  // times a power of ten.
  const step = (ticks[1] ?? 1) - (ticks[0] ?? 0);
  const digits = Math.min(20, Math.max(0, 1 - Math.floor(Math.log10(step))));
  return labels({ minimumFractionDigits: 0, maximumFractionDigits: digits });
}
export function Plot({
  series,
  axis,
  title,
  unit,
  rightUnit,
  adjacent,
  numeric,
  extent,
  target,
  format,
  formatSeries,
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
  const labels = tickLabels(locale, unit, ticks);
  const rightLabels = rightLayout
    ? tickLabels(locale, rightUnit ?? unit, rightLayout.ticks)
    : [];
  const left = 8 + Math.max(...labels.map((l) => l.length)) * 7;
  const pad = rightLabels.length
    ? 16 + Math.max(...rightLabels.map((l) => l.length)) * 7
    : 10;
  const end = width - pad;
  const n = axis.length;
  const bars = series.filter(isBar);
  const space = Math.max(1, end - left);
  const positions = axis.map((a) => (a.trim() ? Number(a) : NaN));
  const low = Math.min(...positions),
    high = Math.max(...positions);
  const centered =
    bars.length > 0 ||
    n === 1 ||
    (!numeric && series.every((s) => s.kind === "dot"));
  const step = space / (centered ? n : n - 1);
  const x = (i: number) =>
    numeric
      ? left +
        (high > low ? ((positions[i] ?? low) - low) / (high - low) : 0.5) *
          space
      : left + step * (i + (centered ? 0.5 : 0));
  const scale = (lo: number, hi: number) => (v: number) =>
    bottom - ((v - lo) / (hi - lo)) * (bottom - top);
  const y = scale(min, max);
  const yRight = rightLayout ? scale(rightLayout.min, rightLayout.max) : y;
  const layers = [
    ...layout.layers.map((s) => ({ ...s, y })),
    ...(rightLayout?.layers ?? []).map((s) => ({ ...s, y: yRight })),
  ];
  // The stacked series of one axis share one place in a band.
  const place = (s: Series) =>
    s.kind === "stack" ? (s.right ? "right" : "left") : s.index;
  const places = [...new Set(bars.map(place))];
  const barCount = places.length;
  // Points can share an x position, so the height decides between them.
  const nearest = (px: number, py: number) => {
    const distance = (i: number) => {
      const heights = layers.flatMap((s) => {
        const point = s.points[i];
        return point ? [Math.abs(s.y(point.end) - py)] : [];
      });
      return [Math.abs(x(i) - px), Math.min(...heights)] as const;
    };
    return axis.reduce((best, _, i) => {
      const [dx, dy] = distance(i);
      const [bestX, bestY] = distance(best);
      return dx < bestX || (dx === bestX && dy < bestY) ? i : best;
    }, 0);
  };
  const band = adjacent ? step : Math.min(60 * barCount, step * 0.72);
  const indexAt = ({ clientX, clientY }: PointerEvent) => {
    const { left: boxLeft = 0, top: boxTop = 0 } =
      box.current?.getBoundingClientRect() ?? {};
    const px = clientX - boxLeft;
    return numeric
      ? nearest(px, clientY - boxTop)
      : Math.max(0, Math.min(n - 1, Math.round((px - x(0)) / step)));
  };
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
              s.label + " " + formatSeries(s, s.values[current ?? 0] ?? NaN)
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
        onPointerMove={(e) => setActive(indexAt(e))}
        onPointerLeave={() => {
          if (anchor === null) setActive(null);
        }}
        onPointerDown={(e) => {
          const i = indexAt(e);
          e.currentTarget.setPointerCapture(e.pointerId);
          setAnchor(i);
          setActive(i);
        }}
        onPointerCancel={() => {
          setAnchor(null);
          setActive(null);
        }}
        onPointerUp={(e) => {
          const i = indexAt(e);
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
        <AxisLabels
          axis={axis}
          x={x}
          left={left}
          end={end}
          centered={centered}
          numeric={numeric}
        />
        {layers.map((s) =>
          isBar(s) ? (
            <Bars
              key={s.index}
              layer={s}
              x={x}
              adjacent={adjacent}
              band={band}
              position={places.indexOf(place(s))}
              places={barCount}
            />
          ) : (
            <Line key={s.index} layer={s} x={x} current={current} />
          )
        )}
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
            width={Math.abs(x(current) - x(anchor))}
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
              <strong>{formatSeries(s, s.values[current] ?? NaN)}</strong>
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

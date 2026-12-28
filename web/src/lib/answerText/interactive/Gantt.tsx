import type { GanttData } from "@onyx-ai/dil/dilRuntime";
import { palette } from "./Plot";

interface GanttProps {
  title: string;
  gantt: GanttData;
  format: (n: number) => string;
}
const width = 600,
  row = 30,
  top = 8;
export function Gantt({ title, gantt, format }: GanttProps) {
  const { rows, start, end, label } = gantt;
  const lo = Math.min(...start),
    hi = Math.max(...end);
  // Whole-number spans cover cells, so "weeks 1-3" fills weeks 1, 2 and 3.
  const cells = [...start, ...end].every(Number.isInteger) && hi - lo < 120;
  const left = 8 + Math.min(16, Math.max(...rows.map((r) => r.length))) * 7;
  const space = width - left - 8;
  const units = cells ? hi - lo + 1 : hi - lo || 1;
  const x = (v: number) => left + ((v - lo) / units) * space;
  const ticks = cells
    ? Array.from({ length: hi - lo + 1 }, (_, i) => lo + i)
    : Array.from({ length: 6 }, (_, i) => lo + (i * (hi - lo)) / 5);
  const every = Math.max(1, Math.ceil((ticks.length * 28) / space));
  const height = top + rows.length * row + 34;
  return (
    <div className="dil-gantt font-secondary-body">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        width="100%"
        role="img"
        aria-label={title}
      >
        {ticks.map(
          (t, i) =>
            i % every === 0 && (
              <g key={i}>
                <line
                  x1={x(t)}
                  x2={x(t)}
                  y1={top}
                  y2={top + rows.length * row}
                  stroke="var(--border-01)"
                />
                <text
                  x={cells ? x(t) + space / units / 2 : x(t)}
                  y={top + rows.length * row + 16}
                  textAnchor="middle"
                  fill="var(--text-03)"
                >
                  {format(t)}
                </text>
              </g>
            )
        )}
        {label && (
          <text
            x={left + space / 2}
            y={height - 2}
            textAnchor="middle"
            fill="var(--text-03)"
          >
            {label}
          </text>
        )}
        {rows.map((name, i) => {
          const a = start[i] ?? lo,
            b = end[i] ?? a;
          return (
            <g key={i}>
              <text
                x={left - 8}
                y={top + i * row + row / 2 + 4}
                textAnchor="end"
                fill="var(--text-02)"
              >
                {name.length > 16 ? name.slice(0, 15) + "…" : name}
              </text>
              <rect
                x={x(a)}
                y={top + i * row + 6}
                width={Math.max(4, x(cells ? b + 1 : b) - x(a))}
                height={row - 12}
                rx={4}
                fill={palette[i % (palette.length - 1)]}
                opacity={0.8}
              >
                <title>{`${name}: ${format(a)}–${format(b)}`}</title>
              </rect>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

import type { HeatmapData } from "@onyx-ai/dil/dilRuntime";
import { ShortLabel } from "./plotMarks";

interface HeatmapProps {
  title: string;
  heatmap: HeatmapData;
  format: (n: number) => string;
}
const width = 600;
export function Heatmap({ title, heatmap, format }: HeatmapProps) {
  const { rows, columns, data } = heatmap;
  const values = data.flat();
  const min = Math.min(...values),
    max = Math.max(...values);
  const left = 8 + Math.min(14, Math.max(...rows.map((r) => r.length))) * 7;
  const cell = (width - left) / columns.length;
  const height = Math.min(28, Math.max(14, cell));
  const top = 18;
  const every = Math.max(
    1,
    Math.ceil((Math.max(...columns.map((c) => c.length)) * 6.5 + 6) / cell)
  );
  const labels = cell >= 18 && height >= 16;
  const share = (v: number) => (max === min ? 1 : (v - min) / (max - min));
  return (
    <div className="dil-heatmap font-secondary-body">
      <svg
        viewBox={`0 0 ${width} ${top + rows.length * height + 24}`}
        width="100%"
        role="img"
        aria-label={title}
      >
        {columns.map(
          (c, j) =>
            j % every === 0 && (
              <text
                key={j}
                x={left + (j + 0.5) * cell}
                y={12}
                textAnchor="middle"
                fill="var(--text-03)"
              >
                {c}
              </text>
            )
        )}
        {rows.map((r, i) => (
          <g key={i}>
            <text
              x={left - 6}
              y={top + (i + 0.5) * height + 4}
              textAnchor="end"
              fill="var(--text-03)"
            >
              <ShortLabel text={r} limit={14} />
            </text>
            {data[i]?.map((v, j) => {
              const t = share(v);
              return (
                <g key={j}>
                  <rect
                    x={left + j * cell + 0.5}
                    y={top + i * height + 0.5}
                    width={Math.max(1, cell - 1)}
                    height={height - 1}
                    rx={2}
                    fill="var(--theme-blue-05)"
                    fillOpacity={0.06 + 0.9 * t}
                  >
                    <title>{`${r} · ${columns[j]}: ${format(v)}`}</title>
                  </rect>
                  {labels && (
                    <text
                      x={left + (j + 0.5) * cell}
                      y={top + (i + 0.5) * height + 4}
                      textAnchor="middle"
                      fontSize={Math.min(11, cell / 2.4)}
                      fill={
                        t > 0.55
                          ? "var(--background-neutral-00)"
                          : "var(--text-02)"
                      }
                      pointerEvents="none"
                    >
                      {format(v)}
                    </text>
                  )}
                </g>
              );
            })}
          </g>
        ))}
        <text
          x={left}
          y={top + rows.length * height + 16}
          fill="var(--text-03)"
        >
          {format(min)}
        </text>
        {[0, 0.25, 0.5, 0.75, 1].map((t, k) => (
          <rect
            key={k}
            x={left + 44 + k * 22}
            y={top + rows.length * height + 7}
            width={20}
            height={10}
            rx={2}
            fill="var(--theme-blue-05)"
            fillOpacity={0.06 + 0.9 * t}
          />
        ))}
        <text
          x={left + 44 + 5 * 22 + 4}
          y={top + rows.length * height + 16}
          fill="var(--text-03)"
        >
          {format(max)}
        </text>
      </svg>
    </div>
  );
}

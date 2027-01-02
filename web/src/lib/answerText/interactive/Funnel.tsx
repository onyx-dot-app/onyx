import type { FunnelData } from "@onyx-ai/dil/dilRuntime";
import { ShortLabel } from "./plotMarks";

interface FunnelProps {
  title: string;
  funnel: FunnelData;
  format: (n: number) => string;
  step: (n: number) => string;
}
const width = 600,
  row = 42;
export function Funnel({ title, funnel, format, step }: FunnelProps) {
  const { labels, data } = funnel;
  const largest = Math.max(...data) || 1;
  const left = 8 + Math.min(16, Math.max(...labels.map((l) => l.length))) * 7;
  const right = 140;
  const space = width - left - right;
  const center = left + space / 2;
  return (
    <div className="dil-funnel font-secondary-body">
      <svg
        viewBox={`0 0 ${width} ${labels.length * row + 4}`}
        width="100%"
        role="img"
        aria-label={title}
      >
        {labels.map((name, i) => {
          const v = data[i] ?? 0;
          // A small stage stays visible, and an empty one has no bar.
          const w = v ? Math.max(1, (v / largest) * space) : 0;
          const prev = i > 0 ? data[i - 1] : undefined;
          const y = 2 + i * row;
          return (
            <g key={i}>
              <text
                x={left - 8}
                y={y + row / 2 + 4}
                textAnchor="end"
                fill="var(--text-02)"
              >
                <ShortLabel text={name} limit={16} />
              </text>
              <rect
                x={center - w / 2}
                y={y + 4}
                width={w}
                height={row - 8}
                rx={4}
                fill="var(--theme-blue-05)"
                fillOpacity={0.85 - (0.5 * i) / Math.max(1, labels.length)}
              />
              <text
                x={width - right + 10}
                y={y + row / 2 - 2}
                fill="var(--text-04)"
                fontWeight="600"
              >
                {format(v)}
              </text>
              {prev ? (
                <text
                  x={width - right + 10}
                  y={y + row / 2 + 12}
                  fill="var(--text-03)"
                >
                  {step((v / prev) * 100)}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

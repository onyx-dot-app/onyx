import type { DonutData } from "@onyx-ai/dil/dilRuntime";
import { palette } from "./plotMarks";

interface DonutProps {
  title: string;
  donut: DonutData;
  format: (n: number) => string;
  percent: (n: number) => string;
}
const size = 220,
  radius = 100;
function arc(start: number, end: number, inner: number) {
  const point = (a: number, r: number) =>
    `${size / 2 + r * Math.sin(a)} ${size / 2 - r * Math.cos(a)}`;
  const large = end - start > Math.PI ? 1 : 0;
  const outer = `M${point(start, radius)} A${radius} ${radius} 0 ${large} 1 ${point(end, radius)}`;
  return inner
    ? `${outer} L${point(end, inner)} A${inner} ${inner} 0 ${large} 0 ${point(start, inner)} Z`
    : `${outer} L${size / 2} ${size / 2} Z`;
}
export function Donut({ title, donut, format, percent }: DonutProps) {
  const { labels, data, hole } = donut;
  const total = data.reduce((a, b) => a + b, 0);
  const inner = hole ? radius * 0.6 : 0;
  const turn = (v: number) => (total ? (v / total) * Math.PI * 2 : 0);
  const slices = data.map((v, i) => {
    const start = turn(data.slice(0, i).reduce((a, b) => a + b, 0));
    return { start, end: start + turn(v), v, i };
  });
  return (
    <div className="dil-donut font-secondary-body">
      <svg
        viewBox={`0 0 ${size} ${size}`}
        width={size}
        height={size}
        role="img"
        aria-label={title}
      >
        {slices.map(({ start, end, v, i }) =>
          v === 0 ? null : end - start >= Math.PI * 2 - 1e-9 ? (
            <circle
              key={i}
              cx={size / 2}
              cy={size / 2}
              r={inner ? (radius + inner) / 2 : radius}
              fill={inner ? "none" : palette[i % palette.length]}
              stroke={inner ? palette[i % palette.length] : undefined}
              strokeWidth={inner ? radius - inner : undefined}
            >
              <title>{`${labels[i]}: ${format(v)}`}</title>
            </circle>
          ) : (
            <path
              key={i}
              d={arc(start, end, inner)}
              fill={palette[i % palette.length]}
              stroke="var(--background-neutral-00)"
              strokeWidth={1.5}
            >
              <title>{`${labels[i]}: ${format(v)}`}</title>
            </path>
          )
        )}
        {hole && (
          <text
            x={size / 2}
            y={size / 2 + 6}
            textAnchor="middle"
            fontSize={18}
            fontWeight="600"
            fill="var(--text-04)"
          >
            {format(total)}
          </text>
        )}
      </svg>
      <ul className="dil-donut-key">
        {labels.map((name, i) => (
          <li key={i}>
            <i style={{ background: palette[i % palette.length] }} />
            <span>{name}</span>
            <strong>{format(data[i] ?? 0)}</strong>
            <span className="text-text-03">
              {percent(total ? ((data[i] ?? 0) / total) * 100 : 0)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export interface Series {
  kind: "trend" | "area" | "column" | "stack" | "dot" | "waterfall";
  label: string;
  values: number[];
  index: number;
  right?: boolean;
}

export function layoutSeries(
  series: Series[],
  target?: number,
  extent: number[] = []
) {
  const positive: number[] = [],
    negative: number[] = [];
  const bounds: number[] = [
    ...(Number.isFinite(target) && target !== undefined ? [target] : []),
    ...extent,
  ];
  const layers = series.map((s) => {
    if (s.kind !== "trend" && s.kind !== "dot") bounds.push(0);
    // A waterfall starts at its first value. A missing value is a total bar.
    let running = 0;
    const points = s.values.map((v, i) => {
      if (s.kind === "waterfall") {
        // A last value equal to the running total is the end bar, not a change.
        const total =
          i === 0 ||
          !Number.isFinite(v) ||
          (i === s.values.length - 1 &&
            Math.abs(v - running) <= Math.abs(running) * 0.005);
        const base = total ? 0 : running;
        running = total ? (Number.isFinite(v) ? v : running) : running + v;
        bounds.push(base, running);
        return { base, end: running, total };
      }
      if (!Number.isFinite(v)) return null;
      const totals = v >= 0 ? positive : negative;
      const base = s.kind === "stack" ? (totals[i] ?? 0) : 0;
      const end = base + v;
      if (!Number.isFinite(end)) return null;
      if (s.kind === "stack") totals[i] = end;
      bounds.push(end);
      return { base, end };
    });
    return { ...s, points };
  });
  const low = bounds.length ? Math.min(...bounds) : 0,
    high = bounds.length ? Math.max(...bounds) : 1;
  const span = high - low || Math.abs(high) * 0.2 || 1;
  const magnitude = 10 ** Math.floor(Math.log10(span / 5));
  const step =
    ([1, 2, 2.5, 5, 10].find((n) => n * magnitude >= span / 5) ?? 10) *
    magnitude;
  const first = Math.floor((low === high ? low - span / 2 : low) / step);
  const last = Math.ceil((low === high ? high + span / 2 : high) / step);
  if (!Number.isFinite(last - first) || last <= first || last - first > 12)
    return null;
  const ticks = Array.from(
    { length: last - first + 1 },
    (_, i) => (first + i) * step
  );
  return { layers, ticks, min: first * step, max: last * step };
}

function csvText(text: string) {
  const safe = /^[\s\p{Cc}]*[=+@-]|^[\t\r\n]/u.test(text) ? "'" + text : text;
  return '"' + safe.replaceAll('"', '""') + '"';
}

export function chartCsv(
  axis: string[],
  series: Series[],
  unit: string,
  target?: { label: string; value: number }
) {
  const header = [
    "",
    ...series.map((s) => s.label + " (" + unit + ")"),
    ...(target ? [target.label + " (" + unit + ")"] : []),
  ];
  return [
    header.map(csvText).join(","),
    ...axis.map((label, i) =>
      [
        csvText(label),
        ...series.map((s) => s.values[i]),
        ...(target ? [target.value] : []),
      ]
        .map((v) => (typeof v === "string" || Number.isFinite(v) ? v : ""))
        .join(",")
    ),
  ].join("\r\n");
}

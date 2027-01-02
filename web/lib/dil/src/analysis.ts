import { MAX_AXIS_STEPS } from "./limits";

export interface Series {
  kind: "trend" | "area" | "column" | "stack" | "dot" | "waterfall";
  label: string;
  values: number[];
  index: number;
  right?: boolean;
  unit?: string;
  /** All values of a waterfall that shows only some of them, and the index of
   * the first one that it shows. Its bars need the total before that one. */
  whole?: { values: number[]; start: number };
}

// A waterfall starts at its first value. A missing value is a total bar, and
// so is a last value equal to the running total.
function waterfall(values: number[]) {
  let running = 0;
  return values.map((v, i) => {
    const total =
      i === 0 ||
      !Number.isFinite(v) ||
      (i === values.length - 1 &&
        Math.abs(v - running) <= Math.abs(running) * 0.005);
    const base = total ? 0 : running;
    running = total ? (Number.isFinite(v) ? v : running) : running + v;
    return { base, end: running, total };
  });
}

/** The values to read out: a waterfall's total bar has its total. */
export function shownValues(kind: Series["kind"], values: number[]) {
  return kind === "waterfall"
    ? waterfall(values).map((p, i) => (p.total ? p.end : (values[i] ?? NaN)))
    : values;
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
    if (s.kind === "waterfall") {
      const { values, start } = s.whole ?? { values: s.values, start: 0 };
      const points = waterfall(values).slice(start, start + s.values.length);
      bounds.push(...points.flatMap((p) => [p.base, p.end]));
      return { ...s, points };
    }
    const points = s.values.map((v, i) => {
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
  if (
    !Number.isFinite(last - first) ||
    last <= first ||
    last - first > MAX_AXIS_STEPS
  )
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

/** `series` holds the values to read out (`shownValues`). */
export function chartCsv(
  axis: string[],
  series: Series[],
  unit: string,
  target?: { label: string; value: number }
) {
  const header = [
    "",
    ...series.map((s) => s.label + " (" + (s.unit ?? unit) + ")"),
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

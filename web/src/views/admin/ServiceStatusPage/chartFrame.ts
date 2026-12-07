/**
 * What both search charts share: height, margins and the time axis.
 */

export const CHART_HEIGHT_CLASS = "h-[96px]";

export const CHART_MARGIN = {
  top: 10,
  right: 20,
  left: 20,
  bottom: 0,
} as const;

export const AXIS_TEXT_COLOR = "var(--text-03)";
export const GRID_COLOR = "var(--border-01)";

export const AXIS_TICK = { fill: AXIS_TEXT_COLOR, fontSize: 11 } as const;

export const SEARCH_COLOR = "var(--theme-green-05)";
export const FAILED_COLOR = "var(--status-error-05)";
export const SAMPLE_COLOR = "var(--text-05)";
export const SAMPLE_OPACITY = 0.1;
export const SAMPLE_MAX_OPACITY = 0.5;
export const BAND_COLOR = "var(--text-05)";
export const BAND_OPACITY = 0.05;
export const HEALTHY_COLOR = "var(--theme-green-05)";
export const SLOW_COLOR = "var(--theme-amber-04)";
export const MARK_COLOR = "var(--text-03)";

/**
 * The time axis: the window ends with the current minute, labeled only at its
 * start and end.
 */
export function timeAxisProps(
  startMs: number,
  endMs: number,
  formatTime: (ms: number) => string
) {
  return {
    type: "number" as const,
    dataKey: "at_ms",
    domain: [startMs, endMs],
    ticks: [startMs, endMs],
    tickFormatter: formatTime,
    tick: AXIS_TICK,
    tickLine: false,
    axisLine: { stroke: GRID_COLOR },
    tickMargin: 6,
    interval: 0 as const,
  };
}

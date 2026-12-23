import { fireEvent, render, screen, within } from "@tests/setup/test-utils";
import { downloadFile } from "@/lib/download";
import type { ChartData } from "./core/dilRuntime";
import { layoutSeries, chartCsv } from "./core/analysis";
import AnswerChart from "./AnswerChart";
jest.mock("@/lib/download", () => ({ downloadFile: jest.fn() }));
const chart = (
  axis: string[],
  rows: [string, ChartData["rows"][number]["kind"], number[]][],
  target?: ChartData["target"]
): ChartData => ({
  axis,
  rows: rows.map(([label, kind, data]) => ({
    label,
    kind,
    format: "number",
    data,
    right: false,
  })),
  target,
  histogram: false,
  extent: [],
});

test("the chart selection, table and CSV use the same rows and columns", () => {
  render(
    <AnswerChart
      title="Volume"
      chart={chart(
        ["Jan", "Feb", "Mar", "Apr"],
        [
          ["A", "trend", [4, NaN, 8, 7]],
          ["B", "trend", [6, 7, 9, 3]],
        ],
        { label: "Goal", value: 6 }
      )}
      format={(n) => (Number.isFinite(n) ? String(n) : "N/A")}
    />
  );
  fireEvent.click(screen.getByRole("button", { name: "B" }));
  const svg = screen.getByRole("slider");
  fireEvent.keyDown(svg, { key: "ArrowRight" });
  fireEvent.keyDown(svg, { key: "ArrowRight", shiftKey: true });
  fireEvent.keyUp(svg, { key: "Shift" });
  fireEvent.click(screen.getByRole("button", { name: "View data" }));
  const table = within(screen.getByRole("table"));
  expect(table.getAllByRole("row")).toHaveLength(3);
  expect(table.getByText("N/A")).toBeVisible();
  expect(table.queryByText("B")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Download CSV" }));
  expect(downloadFile).toHaveBeenCalledWith(
    "chart.csv",
    expect.objectContaining({
      content: '"","A (number)","Goal (number)"\r\n"Feb",,6\r\n"Mar",8,6',
    })
  );
  fireEvent.click(screen.getByRole("button", { name: "Reset zoom" }));
  expect(table.getAllByRole("row")).toHaveLength(5);
});

test("stacked gains and losses use separate baselines and include the target", () => {
  const data = layoutSeries(
    [
      [10, -3, 5],
      [6, -9, -2],
    ].map((values, index) => ({
      kind: "stack",
      index,
      label: "Channel",
      values,
    })),
    25
  );
  expect(data?.layers[1]?.points).toEqual([
    { base: 10, end: 16 },
    { base: -3, end: -12 },
    { base: 0, end: -2 },
  ]);
  expect(data?.max).toBeGreaterThanOrEqual(25);
  expect(data?.min).toBeLessThanOrEqual(-12);
});

test("CSV escapes spreadsheet formulas, quotes, and delimiters without altering negative numbers", () => {
  expect(
    chartCsv(
      ["=A1", 'B,"C"'],
      [{ label: " @id", kind: "trend", index: 0, values: [-8, NaN] }],
      "number"
    )
  ).toBe(`"","' @id (number)"\r\n"'=A1",-8\r\n"B,""C""",`);
});

test("stacks have square edges and contiguous segments on each side of zero", () => {
  render(
    <AnswerChart
      title="Stacks"
      chart={chart(
        ["Jan", "Feb"],
        [
          ["A", "stack", [11, -21]],
          ["B", "stack", [32, -12]],
        ]
      )}
      format={String}
    />
  );
  const bars = screen.getByRole("slider").querySelectorAll("rect");
  expect(bars).toHaveLength(4);
  for (const b of bars) expect(b).not.toHaveAttribute("rx");
  const y = (i: number) => Number(bars[i]?.getAttribute("y"));
  const h = (i: number) => Number(bars[i]?.getAttribute("height"));
  expect(y(0)).toBeCloseTo(y(2) + h(2));
  expect(y(1) + h(1)).toBeCloseTo(y(3));
});

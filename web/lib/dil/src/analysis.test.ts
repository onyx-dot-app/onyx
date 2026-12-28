import { chartCsv, layoutSeries, type Series } from "./analysis";

const series = (kind: Series["kind"], values: number[], index = 0): Series => ({
  kind,
  index,
  label: "S" + index,
  values,
});

test("stacked gains and losses use separate baselines and include the target", () => {
  const data = layoutSeries(
    [series("stack", [10, -3, 5], 0), series("stack", [6, -9, -2], 1)],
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

test.each([
  ["a null end value", [120, 45, -30, NaN], 135],
  ["an end value equal to the running total", [50, 12, -8, 54], 54],
])("a waterfall with %s ends on a total bar", (_, values, end) => {
  const points = layoutSeries([series("waterfall", values)])?.layers[0]?.points;
  expect(points?.[0]).toEqual({ base: 0, end: values[0], total: true });
  expect(points?.[1]).toMatchObject({ base: values[0], total: false });
  expect(points?.at(-1)).toEqual({ base: 0, end, total: true });
});

test("a last waterfall value that differs from the running total is a change", () => {
  const points = layoutSeries([series("waterfall", [50, 12, 30])])?.layers[0]
    ?.points;
  expect(points?.at(-1)).toEqual({ base: 62, end: 92, total: false });
});

test("trends and dots skip missing values and do not force a zero baseline", () => {
  const data = layoutSeries([
    series("trend", [100, NaN, 104]),
    series("dot", [101, 103, 102], 1),
  ]);
  expect(data?.layers[0]?.points[1]).toBeNull();
  expect(data?.min).toBeGreaterThan(0);
});

test("a fixed extent widens the axis and a flat series still gets a range", () => {
  expect(
    layoutSeries([series("trend", [5, 5])], undefined, [0, 40])
  ).toMatchObject({ min: 0, max: 40 });
  const flat = layoutSeries([series("trend", [7, 7])]);
  expect(flat?.min).toBeLessThan(7);
  expect(flat?.max).toBeGreaterThan(7);
  expect(layoutSeries([])).toMatchObject({ min: 0, max: 1 });
});

test("returns no layout when the values overflow", () => {
  expect(
    layoutSeries([series("column", [Number.MAX_VALUE, -Number.MAX_VALUE])])
  ).toBeNull();
  expect(
    layoutSeries([
      series("stack", [Number.MAX_VALUE]),
      series("stack", [Number.MAX_VALUE], 1),
    ])?.layers[1]?.points[0]
  ).toBeNull();
});

test("CSV escapes spreadsheet formulas, quotes, and delimiters without altering negative numbers", () => {
  expect(
    chartCsv(
      ["=A1", 'B,"C"'],
      [{ ...series("trend", [-8, NaN]), label: " @id" }],
      "number"
    )
  ).toBe(`"","' @id (number)"\r\n"'=A1",-8\r\n"B,""C""",`);
});

test("CSV adds a target column", () => {
  expect(
    chartCsv(["Q1"], [series("column", [3])], "usd", {
      label: "Goal",
      value: 5,
    })
  ).toBe(`"","S0 (usd)","Goal (usd)"\r\n"Q1",3,5`);
});

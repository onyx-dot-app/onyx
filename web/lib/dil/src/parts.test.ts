import { createDilParser } from "./dilParser";
import { evaluateDil, numberProp, stringProp } from "./dilRuntime";

const card = (body: string, partial = false, question = "") =>
  evaluateDil(
    createDilParser()(
      '<card title="Test">' + body + (partial ? "" : "</card>"),
      partial
    ),
    new Map(),
    question,
    partial
  ).views[0];
const first = (body: string) => card(body)?.children[0];

test("reads heatmap, gantt, funnel and donut parts", () => {
  expect(
    first(
      `<heatmap rows={["A","B"]} columns={["x","y"]} data={[[1,2],[3,4]]}/>`
    )?.heatmap
  ).toEqual({
    rows: ["A", "B"],
    columns: ["x", "y"],
    data: [
      [1, 2],
      [3, 4],
    ],
  });
  expect(
    first(`<gantt tasks={["Plan"]} start={[1]} end={[4]} label="Week"/>`)?.gantt
  ).toEqual({ rows: ["Plan"], start: [1], end: [4], label: "Week" });
  expect(first(`<funnel labels={["A","B"]} data={[9,3]}/>`)?.funnel).toEqual({
    labels: ["A", "B"],
    data: [9, 3],
  });
  expect(first(`<donut labels={["A","B"]} data={[1,3]}/>`)?.donut).toEqual({
    labels: ["A", "B"],
    data: [1, 3],
    hole: true,
  });
  expect(first(`<pie labels={["A"]} data={[1]}/>`)?.donut?.hole).toBe(false);
  expect(
    first(`<pie labels={["A"]} data={[1]} hole={true}/>`)?.donut?.hole
  ).toBe(true);
});

test("draws a chart with a donut series as a donut part", () => {
  const view = first(
    `<chart labels={["A","B"]}><series type="donut" name="Share" data={[2,2]}/></chart>`
  );
  expect(view?.tag).toBe("donut");
  expect(view?.donut).toEqual({ labels: ["A", "B"], data: [2, 2], hole: true });
});

test.each([
  `<heatmap rows={["A"]} columns={["x"]} data={[[1],[2]]}/>`,
  `<heatmap rows={[]} columns={["x"]} data={[]}/>`,
  `<gantt rows={["A"]} start={[5]} end={[2]}/>`,
  `<gantt rows={["A","B"]} start={[1]} end={[2,3]}/>`,
  `<funnel labels={["A"]} data={[1]}/>`,
  `<funnel labels={["A","B"]} data={[1,-1]}/>`,
  `<donut labels={["A","B"]} data={[0,0]}/>`,
  `<donut labels={["A","B"]} data={[1,-1]}/>`,
  `<donut labels={["A"]} data={[1,2]}/>`,
])("rejects invalid part data %#", (body) => {
  expect(() => card(body)).toThrow();
});

test("reads table markup and rejects ambiguous or nested cells", () => {
  const table = first(
    `<table><column label="A"/><column label="B"/><row><cell>1</cell><cell>2</cell></row></table>`
  );
  expect(table?.props.get("columns")).toEqual(["A", "B"]);
  expect(table?.props.get("rows")).toEqual([["1", "2"]]);
  for (const body of [
    `<table columns={["A"]}><row><cell>1</cell></row></table>`,
    `<table><row><cell><text>1</text></cell></row></table>`,
    `<table><text>x</text></table>`,
    `<table columns={[]} rows={[]}/>`,
    `<table columns={["A","B"]} rows={[["1"]]}/>`,
  ])
    expect(() => card(body)).toThrow();
});

test("draws a series with no type as columns", () => {
  expect(
    first(`<chart labels={["A"]}><series name="A" data={[1]}/></chart>`)?.chart
      ?.rows[0]?.kind
  ).toBe("column");
});

test("puts all series on the left axis when every series asks for the right", () => {
  const chart = first(
    `<chart labels={["A"]}><series name="A" axis="right" data={[1]}/></chart>`
  )?.chart;
  expect(chart?.rows[0]?.right).toBe(false);
});

test("names units, targets and histogram charts", () => {
  const chart = first(
    `<chart labels={["A","B"]} unit="$" min={0} max={10}><series type="histogram" data={[1,2]}/><target label="Goal" value={5}/></chart>`
  )?.chart;
  expect(chart).toMatchObject({
    histogram: true,
    extent: [0, 10],
    target: { label: "Goal", value: 5 },
  });
  expect(chart?.rows[0]).toMatchObject({
    kind: "column",
    label: "Series 1",
    format: "usd",
  });
  expect(
    first(
      `<chart labels={["A"]} unit="%"><series type="area" name="A" data={[1]}/></chart>`
    )?.chart?.rows[0]?.format
  ).toBe("percent");
});

test.each([
  `<chart labels={[]}><series data={[]}/></chart>`,
  `<chart labels={["A"]} unit="!!"><series data={[1]}/></chart>`,
  `<chart labels={["A"]}><series data={[1]} unit="??"/></chart>`,
  `<chart labels={["A"]}><series type="bad-type!" data={[1]}/></chart>`,
  `<chart labels={["A"]}><text>x</text></chart>`,
  `<chart labels={["A"]}><target value={1}/></chart>`,
  `<chart labels={["A"]}><series data={[null]}/></chart>`,
  `<chart labels={["A"]}>${"<series data={[1]}/>".repeat(7)}</chart>`,
])("rejects an invalid chart %#", (body) => {
  expect(() => card(body)).toThrow();
});

test("shows a chart notice beside a metric when the series length is wrong", () => {
  const views = card(
    `<metric label="Total" value={3}/><chart labels={["A","B"]}><series data={[1]}/></chart>`
  )?.children;
  expect(views?.map((v) => v.tag)).toEqual(["metric", "unavailable"]);
  expect(() =>
    card(`<chart labels={["A","B"]}><series data={[1]}/></chart>`)
  ).toThrow();
});

test("skips charts that are still streaming", () => {
  expect(card(`<chart labels={["A"]}>`, true)?.children).toEqual([]);
  expect(
    card(`<chart labels={["A","B"]}><series data={[1]}/></chart>`, true)
      ?.children
  ).toEqual([]);
});

test("flags a dollar chart that looks off by a factor of 1,000", () => {
  const out = evaluateDil(
    createDilParser()(
      `<card title="T"><chart labels={["A","B","C"]} unit="usd"><series name="R" data={[72,96,131]}/></chart></card>`
    ),
    new Map(),
    "Revenue was $72k, $96k and $131k"
  );
  expect(out.suspect).toBe(true);
});

test("validates choices and maps a label default to its value", () => {
  expect(
    first(
      `<select id="p" options={[{label:"A",value:1},{label:"B",value:2}]} default="B"/>`
    )?.props.get("value")
  ).toBe(2);
  expect(
    first(`<choose id="c" options={[{label:"A",id:"a"}]}/>`)?.props.get("value")
  ).toBe("a");
  for (const body of [
    `<choose id="c" options={[]}/>`,
    `<choose id="c" options={["A","A"]}/>`,
    `<choose id="c" options={["A"," "]}/>`,
    `<choose id="c" options={["A","B"]} values={[1,1]}/>`,
    `<choose id="c" options={["A","B"]} value="C"/>`,
  ])
    expect(() => card(body)).toThrow();
});

test("wraps a top-level tab set in a card titled by its tabs", () => {
  const out = evaluateDil(
    createDilParser()(
      `<tabs><tab label="One"><text>1</text></tab><tab title="Two"><text>2</text></tab></tabs>`
    ),
    new Map()
  );
  expect(out.views[0]?.tag).toBe("card");
  expect(out.views[0]?.props.get("title")).toBe("One / Two");
});

test("rejects duplicate bindings and buttons without an action", () => {
  expect(() =>
    card(`{@body const a=1}{@body const a=2}<text>{a}</text>`)
  ).toThrow();
  expect(() =>
    card(
      `{@body const [a,setA]=DIL.useState(1)}{@body const [b,setA]=DIL.useState(2)}`
    )
  ).toThrow();
  expect(() => card(`<button>Go</button>`)).toThrow();
});

test("reads string and number props with fallbacks", () => {
  const p = new Map<string, string | number>([
    ["n", " 4 "],
    ["s", 3],
  ]);
  expect(numberProp(p, "n")).toBe(4);
  expect(numberProp(p, "missing", 2)).toBe(2);
  expect(stringProp(p, "s")).toBe("3");
  expect(stringProp(p, "missing", "x")).toBe("x");
});

import { drawingProps } from "./drawing";
import { changeBinding } from "./events";
import { expression } from "./expressions";

const props = (entries: Record<string, string | number>) =>
  new Map(Object.entries(entries));

test("maps named colors to theme tokens and keeps hex colors", () => {
  expect(drawingProps("rect", props({ fill: "blue", stroke: "gray" }))).toEqual(
    { fill: "var(--theme-blue-05)", stroke: "var(--text-03)" }
  );
  expect(drawingProps("circle", props({ fill: "#2563eb" }))).toEqual({
    fill: "#2563eb",
  });
});

test("keeps valid geometry, styles and transforms", () => {
  expect(
    drawingProps(
      "path",
      props({ d: "M0 0 A10 10 0 0 1 20 20", "stroke-linecap": "round" })
    )
  ).toEqual({ d: "M0 0 A10 10 0 0 1 20 20", strokeLinecap: "round" });
  expect(
    drawingProps(
      "polyline",
      props({
        points: "0,0 4,4",
        strokeDasharray: "4 2",
        transform: "rotate(45) translate(1,2)",
      })
    )
  ).toEqual({
    points: "0,0 4,4",
    strokeDasharray: "4 2",
    transform: "rotate(45) translate(1,2)",
  });
  expect(
    drawingProps(
      "svg",
      props({
        viewBox: "0,0,600,280",
        width: 600,
        xmlns: "x",
        style: "width: 100%; height: auto",
      })
    )
  ).toEqual({ viewBox: "0 0 600 280" });
});

test.each<[string, Record<string, string | number>]>([
  ["rect", { fill: "chartreuse" }],
  ["rect", { x: "" }],
  ["rect", { x: 200000 }],
  ["path", { d: "M0 0 A-1 10 0 0 1 20 20" }],
  ["path", { d: "M0 0 A10 10 0 2 1 20 20" }],
  ["path", { d: "M0 0 A10 10 0 0.0 1 20 20" }],
  ["svg", { viewBox: "0 0 600 10" }],
  ["svg", { viewBox: "0 0 10 600" }],
  ["line", { strokeDasharray: "-1 2" }],
  ["g", { transform: "rotate(1) x translate(1,2)" }],
  ["g", { transform: "scale(1,2,3)" }],
  ["marquee", {}],
])("rejects %s with %o", (tag, entries) => {
  expect(() => drawingProps(tag, props(entries))).toThrow();
});

test("drops a presentation value it does not know", () => {
  expect(drawingProps("text", props({ textAnchor: "left", x: 1 }))).toEqual({
    x: 1,
  });
});

test("binds a control to a setter or an identity arrow only", () => {
  const setters = new Map([["setN", "n"]]);
  expect(changeBinding(expression("setN"), setters)).toBe("n");
  expect(changeBinding(expression("v => setN(v)"), setters)).toBe("n");
  expect(() =>
    changeBinding(expression("async v => setN(v)"), setters)
  ).toThrow();
  expect(() => changeBinding(expression("setM"), setters)).toThrow();
});

test.each(["M0 0 A10 10 0 01 20 20", "M0 0a10 10 0 0120 20", " \n M0 0 L4 4"])(
  "keeps the valid path %j",
  (d) => {
    expect(drawingProps("path", props({ d }))).toEqual({ d });
  }
);

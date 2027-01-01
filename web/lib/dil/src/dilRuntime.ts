import type { Expression } from "acorn";
import { actions, changeBinding, type Changes, type DragAxis } from "./events";
import { drawingProps } from "./drawing";
import type { Syntax } from "./dilParser";
import {
  array,
  scalar,
  finite,
  Evaluator,
  requireValue,
  type Scalar,
  type Scope,
  type Value,
} from "./expressions";
import {
  MAX_CHART_TYPE_CHARACTERS,
  MAX_COMPONENTS,
  MAX_COMPUTATIONS,
  MAX_COORDINATE,
  MAX_HEATMAP_SIDE,
  MAX_ITEMS,
  MAX_OPTIONS,
  MAX_SERIES,
  MAX_SLICES,
  MAX_SLIDER_STEPS,
  MAX_TABLE_CELLS,
  MAX_TABLE_COLUMNS,
  MAX_TASKS,
  MAX_TIMELINE_MS,
  MAX_UNIT_CHARACTERS,
  MIN_TIMELINE_MS,
} from "./limits";
import { hasScaleMismatch } from "./validation";
import type { Series } from "./analysis";

export interface View {
  tag: string;
  key: string;
  props: Scope;
  children: View[];
  binding?: string;
  chart?: ChartData;
  click?: Changes;
  /** The message that a button sends to the chat as the user. */
  send?: string;
  hover?: Changes;
  drag?: { x?: DragAxis; y?: DragAxis };
  drawing?: Record<string, string | number>;
  heatmap?: HeatmapData;
  gantt?: GanttData;
  funnel?: FunnelData;
  donut?: DonutData;
}
export interface ChartData {
  axis: string[];
  rows: {
    label: string;
    kind: Series["kind"];
    format: string;
    data: number[];
    right: boolean;
  }[];
  target?: { label: string; value: number };
  histogram: boolean;
  extent: number[];
  /** Points with numeric labels, which place them on the x axis. */
  numeric: boolean;
}
export interface GanttData {
  rows: string[];
  start: number[];
  end: number[];
  label: string;
}
export interface DonutData {
  labels: string[];
  data: number[];
  hole: boolean;
}
function donut(p: Scope, labels = p.get("labels"), data = p.get("data")) {
  const names = array(labels).map((x) => String(scalar(x)));
  const values = array(data).map((x) => finite(x));
  if (
    names.length < 1 ||
    names.length > MAX_SLICES ||
    values.length !== names.length ||
    values.some((v) => v < 0) ||
    !values.some((v) => v > 0)
  )
    throw Error("Invalid donut");
  return { labels: names, data: values, hole: p.get("hole") !== false };
}
export interface FunnelData {
  labels: string[];
  data: number[];
}
function gantt(p: Scope): GanttData {
  const rows = array(p.get("rows") ?? p.get("tasks")).map((x) =>
    String(scalar(x))
  );
  const start = array(p.get("start")).map((x) => finite(x));
  const end = array(p.get("end")).map((x) => finite(x));
  if (
    !rows.length ||
    rows.length > MAX_TASKS ||
    start.length !== rows.length ||
    end.length !== rows.length ||
    start.some((s, i) => s > (end[i] ?? s))
  )
    throw Error("Invalid gantt");
  return { rows, start, end, label: stringProp(p, "label", "") };
}
function funnel(p: Scope): FunnelData {
  const labels = array(p.get("labels")).map((x) => String(scalar(x)));
  const data = array(p.get("data")).map((x) => finite(x));
  if (
    labels.length < 2 ||
    labels.length > MAX_SLICES ||
    data.length !== labels.length ||
    data.some((v) => v < 0)
  )
    throw Error("Invalid funnel");
  return { labels, data };
}
export interface HeatmapData {
  rows: string[];
  columns: string[];
  data: number[][];
}
const unitPattern = new RegExp(
  `^\\p{L}[\\p{L}\\p{N} /-]{0,${MAX_UNIT_CHARACTERS - 1}}$`,
  "u"
);
function unitName(raw: string) {
  const unit = raw.trim() || "number";
  return unit === "%"
    ? "percent"
    : unit === "$" || unit === "USD"
      ? "usd"
      : unit;
}
export function stringProp(p: Scope, key: string, fallback?: string) {
  return String(scalar(p.get(key) ?? fallback));
}
export function numberProp(p: Scope, key: string, fallback?: number) {
  const n = p.get(key) ?? fallback;
  return finite(typeof n === "string" && n.trim() ? Number(n) : n);
}
// The children of a chart. Its own data is a series when it has no other.
function withSeries(view: View): View[] {
  return view.children.some((c) => c.tag === "series") ||
    !view.props.has("data")
    ? view.children
    : [...view.children, { ...view, tag: "series", children: [] }];
}
// The bindings of one series, such as s1_total.
function publishTotals(scope: Scope, data: number[], index: number) {
  const valid = data.filter(Number.isFinite);
  if (!valid.length) throw Error("Empty series");
  const id = "s" + (index + 1) + "_";
  const sum = finite(valid.reduce((a, b) => a + b, 0));
  scope.set(id + "total", sum);
  scope.set(id + "avg", sum / valid.length);
  scope.set(id + "min", Math.min(...valid));
  scope.set(id + "max", Math.max(...valid));
  scope.set(id + "first", valid[0] ?? null);
  scope.set(id + "last", valid.at(-1) ?? null);
}
// Puts points with numeric labels in the order of their positions.
function placePoints(out: ChartData) {
  const positions = out.axis.map((a) => (a.trim() ? Number(a) : NaN));
  out.numeric =
    out.axis.length > 1 &&
    out.rows.some((r) => r.kind === "dot") &&
    !out.rows.some((r) => ["column", "stack", "waterfall"].includes(r.kind)) &&
    positions.every(Number.isFinite);
  if (!out.numeric) return;
  const order = positions
    .map((_, i) => i)
    .sort((a, b) => (positions[a] ?? 0) - (positions[b] ?? 0));
  out.axis = order.map((i) => out.axis[i] ?? "");
  for (const row of out.rows) row.data = order.map((i) => row.data[i] ?? NaN);
}
function chart(view: View, scope: Scope) {
  const { props } = view;
  const axis = array(props.get("labels")).map((x) => String(scalar(x)));
  const format = unitName(stringProp(props, "unit", "number"));
  if (!axis.length || !unitPattern.test(format)) throw Error();
  const extent = ["min", "max"].flatMap((k) =>
    props.has(k) ? [numberProp(props, k)] : []
  );
  const out: ChartData = {
    axis,
    rows: [],
    histogram: false,
    extent,
    numeric: false,
  };
  let stack: string | undefined;
  const children = withSeries(view);
  for (const child of children) {
    const own = child.props;
    const label = stringProp(
      own,
      "name",
      stringProp(own, "label", "Series " + (out.rows.length + 1))
    );
    if (child.tag === "target" && !out.target) {
      out.target = { label, value: numberProp(own, "value") };
      continue;
    }
    if (child.tag !== "series" || out.rows.length >= MAX_SERIES) throw Error();
    const type = stringProp(own, "type", stringProp(props, "type", "column"));
    const group = own.get("stack");
    const stacked =
      ["stack", "stackedColumn", "stackedBar", "stacked"].includes(type) ||
      ((type === "column" || type === "bar") &&
        (props.get("stacked") === true ||
          group === true ||
          typeof group === "string"));
    if (stacked) {
      const id = typeof group === "string" ? group : "";
      if (stack !== undefined && stack !== id) throw Error("Multiple stacks");
      stack = id;
    }
    if (type === "histogram") out.histogram = true;
    const kind = stacked
      ? "stack"
      : type === "line"
        ? "trend"
        : type === "bar" || type === "histogram"
          ? "column"
          : type === "scatter" || type === "point" || type === "points"
            ? "dot"
            : type;
    // Draw a chart type the renderer lacks as columns, not as a failure.
    const known =
      kind === "column" ||
      kind === "trend" ||
      kind === "area" ||
      kind === "stack" ||
      kind === "dot" ||
      kind === "waterfall";
    if (
      !known &&
      (!/^[a-z]+$/i.test(kind) || kind.length > MAX_CHART_TYPE_CHARACTERS)
    )
      throw Error();
    const data = array(own.get("data")).map((x) =>
      x === null ? NaN : finite(x)
    );
    if (data.length !== axis.length) return null;
    const right = stringProp(own, "axis", "left") === "right";
    const unit = unitName(stringProp(own, "unit", right ? "number" : format));
    if (!unitPattern.test(unit)) throw Error();
    out.rows.push({
      kind: known ? kind : "column",
      label,
      format: unit,
      data,
      right,
    });
  }
  if (!out.rows.length) throw Error("Empty chart");
  if (out.rows.every((r) => r.right))
    out.rows.forEach((r) => (r.right = false));
  // Only publish derived bindings after every series has passed validation.
  out.rows.forEach(({ data }, index) => publishTotals(scope, data, index));
  return out;
}
function heatmap(p: Scope): HeatmapData {
  const rows = array(p.get("rows")).map((x) => String(scalar(x)));
  const columns = array(p.get("columns")).map((x) => String(scalar(x)));
  const data = array(p.get("data")).map((row) =>
    array(row).map((x) => finite(x))
  );
  if (
    !rows.length ||
    !columns.length ||
    rows.length > MAX_HEATMAP_SIDE ||
    columns.length > MAX_HEATMAP_SIDE ||
    data.length !== rows.length ||
    data.some((row) => row.length !== columns.length)
  )
    throw Error("Invalid heatmap");
  return { rows, columns, data };
}
const aliases = new Map([
  ["expandable", "detail"],
  ["details", "detail"],
  ["p", "text"],
  ["h3", "heading"],
  ["ul", "list"],
  ["li", "item"],
  ["selector", "choose"],
  ["tr", "row"],
  ["td", "cell"],
  ["th", "cell"],
]);
function readTableMarkup(children: View[], props: Scope) {
  const columns: string[] = [];
  const rows: string[][] = [];
  for (const child of children) {
    if (child.tag === "column" && !rows.length && !child.children.length) {
      columns.push(stringProp(child.props, "label"));
    } else if (child.tag === "row") {
      rows.push(
        child.children.map((cell) => {
          if (
            cell.tag !== "cell" ||
            cell.children.some((c) => c.tag !== "literal")
          )
            throw Error("Invalid cell");
          return cell.children
            .map((c) => stringProp(c.props, "value"))
            .join("");
        })
      );
    } else throw Error("Invalid row");
  }
  if (props.has("rows") || props.has("columns")) throw Error("Ambiguous table");
  // An HTML-style table puts its header cells in the first row.
  if (!columns.length && rows.length > 1) columns.push(...(rows.shift() ?? []));
  props.set("rows", rows);
  props.set("columns", columns);
}
const tags = new Set(
  "card box row grid list item text strong em br heading badge metric slider timeline choose select input toggle button chart target series heatmap gantt funnel donut pie tab tabs table progress divider detail".split(
    " "
  )
);
// The views whose children flow as text.
const inline = new Set(["text", "tspan", "heading", "item", "strong", "em"]);
// Models write **bold** in card text, as in Markdown.
function emphasis(text: string, key: string): View[] {
  return text.split(/\*\*([^*]+)\*\*/).flatMap((part, i) => {
    if (!part) return [];
    const literal: View = {
      tag: "literal",
      key: key + "." + i,
      props: new Map([["value", part]]),
      children: [],
    };
    return i % 2
      ? [{ ...literal, tag: "strong", props: new Map(), children: [literal] }]
      : [literal];
  });
}
// A grid's column count, also from CSS tracks: "200px 1fr", "repeat(3, 1fr)".
function columnCount(value: Value | undefined) {
  if (typeof value !== "string" || !Number.isNaN(Number(value))) return value;
  const repeat = /^repeat\(\s*(\d+)/.exec(value);
  return repeat ? Number(repeat[1]) : value.trim().split(/\s+/).length;
}
const controls = new Set([
  "slider",
  "timeline",
  "choose",
  "select",
  "input",
  "toggle",
]);
// A real day of the calendar, as YYYY-MM-DD, that a date field can show.
// 2027-02-29 is none, and a JavaScript date reads the year 99 as 1999.
function isDate(text: string) {
  const day = new Date(text + "T00:00Z");
  return (
    /^(?!00)\d{4}-\d\d-\d\d$/.test(text) &&
    Number.isFinite(day.getTime()) &&
    day.toISOString().startsWith(text)
  );
}
// A number, a date, or text for every other type. A default that is not a
// date leaves the date empty.
function fieldValue(p: Scope, value: Value = ""): Scalar {
  const type = stringProp(p, "type", "text");
  if (type === "number") return finite(Number(scalar(value)));
  const text = String(scalar(value));
  return type === "date" && !isDate(text) ? "" : text;
}
// The options of a selector, and the value that a choice stands for: the
// value itself, or its label.
function choices(p: Scope) {
  const raw = array(p.get("options"));
  const options = raw.map((o) =>
    scalar(o instanceof Map ? (o.get("label") ?? o.get("title")) : o)
  );
  const values = p.has("values")
    ? array(p.get("values")).map(scalar)
    : raw.map((o) =>
        scalar(o instanceof Map ? (o.get("value") ?? o.get("id")) : o)
      );
  if (
    !options.length ||
    options.length > MAX_OPTIONS ||
    options.length !== values.length ||
    options.some((x) => !String(x).trim()) ||
    new Set(options.map(String)).size !== options.length ||
    new Set(values).size !== values.length
  )
    throw Error("Invalid options");
  const pick = (choice: Value | undefined): Scalar => {
    const chosen = scalar(choice ?? values[0]);
    if (values.includes(chosen)) return chosen;
    const matches = values.filter(
      (v, i) => String(v) === String(chosen) || options[i] === chosen
    );
    if (matches.length !== 1) throw Error("Unknown selection");
    return scalar(matches[0]);
  };
  return { options, values, pick };
}
// Models write some properties in more than one way.
function normalizeProps(tag: string, p: Scope) {
  if ((tag === "detail" || tag === "tab") && !p.has("label") && p.has("title"))
    p.set("label", stringProp(p, "title"));
  if (tag === "grid" && p.has("columns"))
    p.set("columns", columnCount(p.get("columns")) ?? 2);
  const unit = p.get("unit");
  if (typeof unit === "string") p.set("unit", unitName(unit));
  if (controls.has(tag) && !p.has("value")) {
    const fallback = p.get("defaultValue") ?? p.get("default");
    if (fallback !== undefined) p.set("value", fallback);
  }
  const value = p.get("value");
  if (tag === "metric" && typeof value === "string") {
    const trimmed = value.trim();
    const numeric =
      p.get("unit") === "usd"
        ? trimmed.replace(/^\$/, "")
        : p.get("unit") === "percent"
          ? trimmed.replace(/%$/, "")
          : trimmed;
    if (/^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$/.test(numeric))
      p.set("value", finite(Number(numeric.replaceAll(",", ""))));
  }
}
function setterName(id: string) {
  return "set" + id.charAt(0).toUpperCase() + id.slice(1);
}
// The value that a control shows: what the user chose, a value that the card
// already has under its name, or its default. Completes the control's props.
function controlValue(
  tag: string,
  p: Scope,
  chosen: Scalar | undefined,
  inherited: Value | undefined
): Scalar {
  const initial = chosen ?? inherited ?? p.get("value");
  if (tag === "slider" || tag === "timeline") {
    if (tag === "timeline") {
      const duration = numberProp(p, "duration", 6000);
      if (duration < MIN_TIMELINE_MS || duration > MAX_TIMELINE_MS)
        throw Error("Invalid duration");
      p.set("duration", duration);
    }
    const min = numberProp(p, "min"),
      max = numberProp(p, "max"),
      step = numberProp(p, "step", 1);
    if (min >= max || step <= 0 || (max - min) / step > MAX_SLIDER_STEPS)
      throw Error("Slider range");
    const n = finite(chosen ?? inherited ?? numberProp(p, "value", min));
    if (n < min || n > max) throw Error();
    return n;
  }
  if (tag === "input") return fieldValue(p, initial);
  if (tag === "toggle") {
    if (typeof (initial ?? false) !== "boolean") throw Error("Invalid toggle");
    return initial === true;
  }
  const { options, values, pick } = choices(p);
  p.set("options", options);
  p.set("values", values);
  return pick(initial);
}
// A handle moves in a line with its value. A formula that rounds is off by a
// part of the range; one that curves is off by more.
const MAX_DRAG_ERROR = 0.1;
// Where a handle can move on one axis, and how its position gives the value.
function dragAxis(
  axis: "X" | "Y",
  props: Syntax["props"],
  scope: Scope,
  setters: ReadonlyMap<string, string>,
  evaluator: Evaluator
): DragAxis | undefined {
  const setter = props.get("drag" + axis);
  if (!setter) return;
  // A handler may map the pointer to a value: (x) => setValue(f(x)).
  const mapped =
    typeof setter !== "string" &&
    setter.type === "ArrowFunctionExpression" &&
    setter.params.length === 1 &&
    setter.params[0]?.type === "Identifier" &&
    setter.body.type === "CallExpression" &&
    setter.body.callee.type === "Identifier" &&
    setter.body.arguments.length === 1 &&
    setter.body.arguments[0]?.type !== "SpreadElement"
      ? {
          param: setter.params[0].name,
          name: setter.body.callee.name,
          value: setter.body.arguments[0],
        }
      : null;
  if (typeof setter === "string" || (setter.type !== "Identifier" && !mapped))
    throw Error("Invalid handle");
  const id = requireValue(
    setters.get(
      mapped ? mapped.name : setter.type === "Identifier" ? setter.name : ""
    )
  );
  const bounds: Scope = new Map();
  for (const name of ["min", "max"]) {
    const bound = requireValue(props.get(name + axis));
    bounds.set(
      name,
      typeof bound === "string" ? bound : evaluator.run(bound, scope)
    );
  }
  const low = numberProp(bounds, "min"),
    high = numberProp(bounds, "max"),
    current = finite(scope.get(id));
  if (low >= high || low < -MAX_COORDINATE || high > MAX_COORDINATE)
    throw Error("Invalid drag range");
  const valueAt = (expr: Expression, name: string, n: number) =>
    finite(evaluator.run(expr, new Map(scope).set(name, n)));
  let scale = 1,
    offset = 0;
  if (mapped?.value) {
    const atLow = valueAt(mapped.value, mapped.param, low),
      atHigh = valueAt(mapped.value, mapped.param, high);
    if (atLow === atHigh) throw Error("Invalid drag range");
    const middle = valueAt(mapped.value, mapped.param, (low + high) / 2);
    if (
      Math.abs(middle - (atLow + atHigh) / 2) >
      Math.abs(atHigh - atLow) * MAX_DRAG_ERROR
    )
      throw Error("Handle not linear");
    scale = (high - low) / (atHigh - atLow);
    offset = low - atLow * scale;
  } else {
    // The handle may sit at a formula of the value, such as 50 + 12 * n.
    const position = ["c" + axis.toLowerCase(), axis.toLowerCase()]
      .map((name) => props.get(name))
      .find((x) => x !== undefined && typeof x !== "string");
    if (position && typeof position !== "string") {
      const here = valueAt(position, id, current),
        next = valueAt(position, id, current + 1);
      if (next !== here) {
        scale = next - here;
        offset = here - current * scale;
        for (const end of [low, high]) {
          const at = valueAt(position, id, (end - offset) / scale);
          if (Math.abs(at - end) > (high - low) * MAX_DRAG_ERROR)
            throw Error("Handle not linear");
        }
      }
    }
  }
  if (!scale || !Number.isFinite(scale) || !Number.isFinite(offset))
    throw Error("Invalid drag range");
  const ends = [(low - offset) / scale, (high - offset) / scale];
  const whole =
    Number.isInteger(current) &&
    ends.every((n) => Math.abs(n - Math.round(n)) < 1e-6);
  const min = whole ? Math.round(Math.min(...ends)) : Math.min(...ends),
    max = whole ? Math.round(Math.max(...ends)) : Math.max(...ends);
  if (current < min - 1e-6 || current > max + 1e-6)
    throw Error("Invalid drag range");
  return { id, min, max, value: current, scale, offset, whole };
}
function checkDrawing(tag: string, children: View[]) {
  if (
    tag === "text" || tag === "tspan"
      ? children.some((x) => x.tag !== "literal" && x.tag !== "tspan")
      : children.some((x) => !x.drawing) ||
        (tag !== "g" && tag !== "svg" && children.length)
  )
    throw Error("Invalid drawing content");
}
// Reads the data of a view that draws as one part.
function addPart(view: View, scope: Scope) {
  const { tag, props: p } = view;
  if (tag === "heatmap") view.heatmap = heatmap(p);
  if (tag === "gantt") view.gantt = gantt(p);
  if (tag === "funnel") view.funnel = funnel(p);
  if (tag === "donut" || tag === "pie") {
    view.donut = donut(p);
    if (tag === "pie") view.donut.hole = p.get("hole") === true;
  }
  if (tag !== "chart") return;
  // A chart whose one series is a pie or donut draws as a donut part. With more
  // series it draws as columns, which show them all.
  const [ring, ...others] = withSeries(view).filter((x) => x.tag === "series");
  if (!ring || others.length) return;
  const type = stringProp(ring.props, "type", stringProp(p, "type", ""));
  if (!["pie", "donut", "doughnut"].includes(type)) return;
  view.donut = donut(p, p.get("labels"), ring.props.get("data"));
  view.donut.hole = type !== "pie";
  if (!p.has("unit")) p.set("unit", ring.props.get("unit") ?? "number");
  publishTotals(scope, view.donut.data, 0);
  view.tag = "donut";
}
export function evaluateDil(
  root: Syntax,
  state: ReadonlyMap<string, Scalar>,
  question = "",
  partial = false,
  compute?: (code: string, inputs: Record<string, Scalar>) => Scope
) {
  const evaluator = new Evaluator();
  const card = root.children.find((x) => x.tag === "card");
  let computed = 0;
  const setters = new Map<string, string>();
  // The setters of timelines. A state that names one of them replaces it.
  const automatic = new Set<string>();
  const addSetter = (id: string, binding: string) => {
    const name = setterName(id);
    if (setters.has(name) && !automatic.has(name)) return;
    setters.set(name, binding);
    automatic.add(name);
  };
  const bindings = new Set<string>();
  const states = new Set<string>();
  const early = new Set<string>();
  const named = new Set<string>();
  let remaining = MAX_COMPONENTS,
    suspect = false,
    cells = 0;
  function computeResults(code: string | Expression | undefined, scope: Scope) {
    if (
      !compute ||
      computed >= MAX_COMPUTATIONS ||
      partial ||
      typeof code !== "string" ||
      (!computed && scope.has("result"))
    )
      throw Error("Invalid computation");
    computed++;
    const inputs: Record<string, Scalar> = Object.create(null);
    for (const [id, x] of scope) {
      if (x !== null && typeof x !== "object") inputs[id] = scalar(x);
    }
    const outputs = compute(code, inputs);
    const previous = scope.get("result");
    const result =
      previous instanceof Map ? new Map([...previous, ...outputs]) : outputs;
    if (result.size > MAX_ITEMS) throw Error("Object limit");
    scope.set("result", result);
    for (const [name, output] of outputs) {
      if (!scope.has(name)) scope.set(name, output);
    }
  }
  function readProps(
    tag: string,
    props: Syntax["props"],
    scope: Scope,
    drawing: boolean
  ) {
    const p: Scope = new Map();
    let binding: string | undefined;
    const events: Pick<View, "hover" | "click" | "drag"> = {};
    for (const [name, v] of props) {
      if (
        tag === "#let" &&
        name === "value" &&
        typeof v !== "string" &&
        v.type === "ArrowFunctionExpression"
      ) {
        p.set(name, evaluator.define(v, scope));
        continue;
      }
      if (
        name === "onChange" &&
        !drawing &&
        controls.has(tag) &&
        typeof v !== "string"
      ) {
        binding = changeBinding(v, setters);
      } else if (name === "onClick" && (drawing || tag === "button")) {
        events.click = actions(v, setters, evaluator, scope);
      } else if (name === "onHover" && drawing) {
        events.hover = actions(v, setters, evaluator, scope);
      } else if (drawing && /^(drag|min|max)[XY]$/.test(name)) {
        continue;
      } else if (name.startsWith("on")) throw Error("Unknown event");
      else p.set(name, typeof v === "string" ? v : evaluator.run(v, scope));
    }
    return { p, binding, events };
  }
  function declare(tag: string, p: Scope, scope: Scope) {
    const id = stringProp(p, "id");
    const value = p.get("value");
    // A control with the name of a constant already gave it a value.
    if (tag === "#let" && named.delete(id)) return;
    if (scope.has(id)) throw Error("Duplicate binding");
    if (tag === "#state") {
      const setter = stringProp(p, "setter");
      if (
        (setters.has(setter) && !automatic.delete(setter)) ||
        bindings.has(id)
      )
        throw Error();
      setters.set(setter, id);
      states.add(id);
      bindings.add(id);
      scope.set(id, state.get(id) ?? scalar(value));
    } else scope.set(id, value ?? null);
  }
  function iteration(p: Scope, scope: Scope, item: Value, index: number) {
    evaluator.spend(scope.size + 1);
    const local = new Map(scope);
    const id = stringProp(p, "id");
    if (id.startsWith("[")) {
      const items = array(item);
      id.slice(1, -1)
        .split(",")
        .forEach((name, k) => local.set(name, items[k] ?? null));
    } else local.set(id, item);
    local.set(stringProp(p, "index"), index);
    return local;
  }
  function bindControl(
    tag: string,
    p: Scope,
    bound: string | undefined,
    scope: Scope,
    panel: string
  ) {
    const name = bound ?? stringProp(p, "id");
    let binding = bound;
    if (!binding) {
      // A control in a tab has its own value, unless it names a state.
      const shared = !panel || (states.has(name) && scope.has(name));
      binding = shared ? name : "control:" + panel + ":" + name;
      if (bindings.has(binding) && !scope.has(name)) throw Error();
      bindings.add(binding);
    }
    // The control itself decides over an early value.
    const inherited =
      binding === name && !early.delete(name) ? scope.get(name) : undefined;
    const value = controlValue(tag, p, state.get(binding), inherited);
    p.set("value", value);
    scope.set(name, value);
    if (tag === "timeline" && binding !== name) {
      addSetter(name, binding);
      // An updater reads the value under the name that it writes.
      scope.set(binding, value);
    }
    return binding;
  }
  function countCells(p: Scope) {
    const cols = array(p.get("columns"));
    const rows = array(p.get("rows"));
    cells += cols.length * (rows.length + 1);
    if (
      !cols.length ||
      cols.length > MAX_TABLE_COLUMNS ||
      cells > MAX_TABLE_CELLS ||
      rows.some((r) => array(r).length !== cols.length)
    )
      throw Error();
  }
  function walk(
    nodes: Syntax[],
    scope: Scope,
    path: string,
    drawing = false,
    panel = "",
    parent = ""
  ): View[] {
    const result: View[] = [];
    for (const node of nodes) {
      const { props } = node;
      const tag = drawing
        ? node.tag
        : node.tag === "column" && parent !== "table"
          ? "box"
          : (aliases.get(node.tag) ?? node.tag);
      if (--remaining < 0) throw Error("Too many components");
      const key = path + "." + node.key;
      if (tag === "#compute") {
        computeResults(props.get("code"), scope);
        continue;
      }
      const read = readProps(tag, props, scope, drawing);
      const { p, events } = read;
      let { binding } = read;
      normalizeProps(tag, p);
      const value = p.get("value");
      if (tag === "#let" || tag === "#state") {
        declare(tag, p, scope);
        continue;
      }
      if (tag === "#if") {
        result.push(
          ...walk(
            value ? node.children : node.alternate,
            new Map(scope),
            key,
            drawing,
            panel,
            parent
          )
        );
        continue;
      }
      if (tag === "#each") {
        array(value).forEach((v, i) => {
          const local = iteration(p, scope, v, i);
          result.push(
            ...walk(node.children, local, key + "." + i, drawing, panel, parent)
          );
        });
        continue;
      }
      if (tag === "#literal" || tag === "#value") {
        const text = String(scalar(value));
        // As in JSX: a space between two parts of a text stays, but not the
        // indentation of a line.
        if (!text.trim() && !(inline.has(parent) && /^ +$/.test(text)))
          continue;
        if (tag === "#literal" && text.trim() === "}" && nodes.at(-1) === node)
          continue;
        const parts =
          tag === "#literal" && !drawing && ["text", "item"].includes(parent)
            ? emphasis(text, key)
            : [{ tag: "literal", key, props: p, children: [] }];
        // This node already counts as one component.
        remaining -= parts.length - 1;
        if (remaining < 0) throw Error("Too many components");
        result.push(...parts);
        continue;
      }
      if (drawing || tag === "svg") {
        if (drawing && tag === "svg") throw Error("Nested drawing");
        for (const axis of ["X", "Y"] as const) {
          const drag = dragAxis(axis, props, scope, setters, evaluator);
          if (!drag) continue;
          if (events.click) throw Error("Invalid handle");
          events.drag ??= {};
          events.drag[axis === "X" ? "x" : "y"] = drag;
        }
        const attrs = drawingProps(tag, p);
        const children = walk(node.children, scope, key, true, "", tag);
        checkDrawing(tag, children);
        result.push({
          tag,
          key,
          props: p,
          children,
          binding,
          ...events,
          drawing: attrs,
        });
        continue;
      }
      if (
        !tags.has(tag) &&
        !(parent === "table" && tag === "column") &&
        !(parent === "row" && tag === "cell")
      )
        throw Error("Unknown tag");
      if (controls.has(tag)) {
        binding = bindControl(tag, p, binding, scope, panel);
      }
      if (tag === "button" && !events.click && !p.has("send"))
        throw Error("Missing action");
      const children = walk(
        node.children,
        tag === "tab" ? new Map(scope) : scope,
        key,
        false,
        tag === "tab" ? key : panel,
        tag
      );
      if (tag === "table") {
        if (children.length) readTableMarkup(children, p);
        countCells(p);
      }
      const view: View = { tag, key, props: p, children, binding, ...events };
      if (tag === "button" && p.has("send")) view.send = stringProp(p, "send");
      addPart(view, scope);
      if (p.get("unit") === "usd")
        suspect ||= hasScaleMismatch(
          question,
          view.donut?.data ?? view.funnel?.data ?? []
        );
      if (view.tag === "chart") {
        const built =
          children.some((x) => x.tag === "series") || !partial
            ? chart(view, scope)
            : null;
        if (!built) {
          if (partial) continue;
          // The numbers next to a broken chart are still useful.
          if (!nodes.some((x) => x.tag === "metric" || x.tag === "table"))
            throw Error("Series length");
          view.tag = "unavailable";
        } else {
          view.chart = built;
          suspect ||= built.rows.some(
            (r) => r.format === "usd" && hasScaleMismatch(question, r.data)
          );
          // After the check, which needs the order that the model wrote.
          placePoints(built);
        }
      }
      result.push(view);
    }
    return result;
  }
  // Models often reference a control in a headline before drawing the control.
  // Its value then is its default, if that needs only constants of the card.
  // This pass has its own budget, so it cannot stop a card.
  const reader = new Evaluator();
  const constants: Scope = new Map();
  const isControl = ({ tag }: Syntax) => controls.has(aliases.get(tag) ?? tag);
  // A constant with the name of a control has the value that the user chose.
  const chosen = new Map(
    card?.children.filter(isControl).flatMap(({ props }) => {
      const id = props.get("id");
      const value = typeof id === "string" ? state.get(id) : undefined;
      return typeof id === "string" && value !== undefined ? [[id, value]] : [];
    })
  );
  for (const { tag, props } of card?.children ?? []) {
    const id = props.get("id"),
      v = props.get("value");
    if (tag !== "#let" || typeof id !== "string" || !v || typeof v === "string")
      continue;
    try {
      constants.set(
        id,
        chosen.get(id) ??
          (v.type === "ArrowFunctionExpression"
            ? reader.define(v, constants)
            : reader.run(v, constants))
      );
    } catch {
      // It needs a control or a computation.
    }
  }
  function earlyValue(
    tag: string,
    props: Syntax["props"],
    chosen: Scalar | undefined
  ) {
    const p: Scope = new Map();
    const read = (name: string) => {
      const v = props.get(name);
      if (v !== undefined)
        p.set(name, typeof v === "string" ? v : reader.run(v, constants));
    };
    try {
      const names = ["type", "value", "defaultValue", "default"];
      names.forEach(read);
      normalizeProps(tag, p);
      if (tag === "input") return fieldValue(p, chosen ?? p.get("value"));
      if (chosen !== undefined) return chosen;
      if (tag === "slider" || tag === "timeline") {
        if (!p.has("value")) read("min");
        return numberProp(p, p.has("value") ? "value" : "min");
      }
      if (tag === "choose" || tag === "select") {
        ["options", "values"].forEach(read);
        return choices(p).pick(p.get("value"));
      }
      return controlValue(tag, p, undefined, undefined);
    } catch {
      return chosen;
    }
  }
  const initial: Scope = new Map();
  const declared = (tag: string, id: string) =>
    card?.children.some((n) => n.tag === tag && n.props.get("id") === id);
  for (const node of card?.children ?? []) {
    const tag = aliases.get(node.tag) ?? node.tag;
    const id = node.props.get("id");
    if (!controls.has(tag) || typeof id !== "string" || declared("#state", id))
      continue;
    // A control with the name of a constant starts with the constant's value.
    const constant = declared("#let", id);
    const start = constant
      ? constants.get(id)
      : earlyValue(tag, node.props, state.get(id));
    if (start !== undefined) {
      initial.set(id, start);
      (constant ? named : early).add(id);
    }
  }
  // A timeline gives its card a setter, such as setT for the id t. In a tab it
  // does so when it is drawn (`bindControl`), because its value is the tab's.
  function addSetters(nodes: Syntax[]) {
    for (const { tag, props, children, alternate } of nodes) {
      const id = props.get("id");
      if (tag === "timeline" && typeof id === "string") addSetter(id, id);
      if (tag !== "tab") addSetters([...children, ...alternate]);
    }
  }
  addSetters(card?.children ?? []);
  const views = walk(root.children, initial, "");
  const only = views[0];
  if (
    views.length === 1 &&
    only?.tag === "tabs" &&
    only.children.length &&
    only.children.every((x) => x.tag === "tab")
  ) {
    const title = stringProp(
      only.props,
      "title",
      only.children.map((x) => stringProp(x.props, "label", "")).join(" / ")
    );
    return {
      views: [
        {
          tag: "card",
          key: "root",
          props: new Map<string, Scalar>([["title", title]]),
          children: views,
        },
      ],
      suspect,
    };
  }
  return { views, suspect };
}

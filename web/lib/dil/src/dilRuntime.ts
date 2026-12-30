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
    names.length > 12 ||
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
    rows.length > 40 ||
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
    labels.length > 12 ||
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
const unitPattern = /^\p{L}[\p{L}\p{N} /-]{0,23}$/u;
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
function chart(view: View, scope: Scope) {
  const p = view.props;
  const axis = array(p.get("labels")).map((x) => String(scalar(x)));
  const format = unitName(stringProp(p, "unit", "number"));
  if (!axis.length || !unitPattern.test(format)) throw Error();
  const extent = ["min", "max"].flatMap((k) =>
    p.has(k) ? [numberProp(p, k)] : []
  );
  const out: ChartData = { axis, rows: [], histogram: false, extent };
  let stack: string | undefined;
  const children = view.children.some((c) => c.tag === "series")
    ? view.children
    : p.has("data")
      ? [{ ...view, tag: "series", children: [] }]
      : view.children;
  for (const child of children) {
    const a = child.props;
    const label = stringProp(
      a,
      "name",
      stringProp(a, "label", "Series " + (out.rows.length + 1))
    );
    if (child.tag === "target" && !out.target) {
      out.target = { label, value: numberProp(a, "value") };
      continue;
    }
    if (child.tag !== "series" || out.rows.length >= 6) throw Error();
    const type = stringProp(a, "type", stringProp(p, "type", "column"));
    const group = a.get("stack");
    const stacked =
      ["stack", "stackedColumn", "stackedBar", "stacked"].includes(type) ||
      ((type === "column" || type === "bar") &&
        (p.get("stacked") === true ||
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
    if (!known && !/^[a-z]{1,24}$/i.test(kind)) throw Error();
    const data = array(a.get("data")).map((x) =>
      x === null ? NaN : finite(x)
    );
    if (data.length !== axis.length) return null;
    const right = stringProp(a, "axis", "left") === "right";
    const own = unitName(stringProp(a, "unit", right ? "number" : format));
    if (!unitPattern.test(own)) throw Error();
    out.rows.push({
      kind: known ? kind : "column",
      label,
      format: own,
      data,
      right,
    });
  }
  if (!out.rows.length) throw Error("Empty chart");
  if (out.rows.every((r) => r.right))
    out.rows.forEach((r) => (r.right = false));
  // Only publish derived bindings after every series has passed validation.
  out.rows.forEach(({ data }, index) => {
    const valid = data.filter(Number.isFinite);
    if (!valid.length) throw Error();
    const id = "s" + (index + 1) + "_";
    const sum = valid.reduce((a, b) => a + b, 0);
    scope.set(id + "total", sum);
    scope.set(id + "avg", sum / valid.length);
    scope.set(id + "min", Math.min(...valid));
    scope.set(id + "max", Math.max(...valid));
    scope.set(id + "first", valid[0] ?? null);
    scope.set(id + "last", valid.at(-1) ?? null);
  });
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
    rows.length > 60 ||
    columns.length > 60 ||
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
const datePattern = /^\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])$/;
// A number, a date, or text for every other type. A default that is not a
// date leaves the date empty.
function fieldValue(p: Scope, value: Value = ""): Scalar {
  const type = stringProp(p, "type", "text");
  if (type === "number") return finite(Number(scalar(value)));
  const text = String(scalar(value));
  return type === "date" && !datePattern.test(text) ? "" : text;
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
  const bindings = new Set<string>();
  let remaining = 960,
    suspect = false,
    cells = 0;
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
        const code = props.get("code");
        if (
          !compute ||
          computed >= 4 ||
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
        scope.set(
          "result",
          previous instanceof Map ? new Map([...previous, ...outputs]) : outputs
        );
        for (const [name, output] of outputs) {
          if (!scope.has(name)) scope.set(name, output);
        }
        continue;
      }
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
          const id = props.get("id");
          if (typeof id !== "string") throw Error("Invalid function");
          evaluator.define(id, v, scope);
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
      if (
        (tag === "detail" || tag === "tab") &&
        !p.has("label") &&
        p.has("title")
      )
        p.set("label", stringProp(p, "title"));
      if (tag === "grid" && p.has("columns"))
        p.set("columns", columnCount(p.get("columns")) ?? 2);
      const unit = p.get("unit");
      if (unit === "%" || unit === "USD" || unit === "$")
        p.set("unit", unit === "%" ? "percent" : "usd");
      if (controls.has(tag) && !p.has("value")) {
        const fallback = p.get("defaultValue") ?? p.get("default");
        if (fallback !== undefined) p.set("value", fallback);
      }
      const rawValue = p.get("value");
      if (tag === "metric" && typeof rawValue === "string") {
        const trimmed = rawValue.trim();
        const numeric =
          p.get("unit") === "usd"
            ? trimmed.replace(/^\$/, "")
            : p.get("unit") === "percent"
              ? trimmed.replace(/%$/, "")
              : trimmed;
        if (/^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$/.test(numeric))
          p.set("value", finite(Number(numeric.replaceAll(",", ""))));
      }
      const value = p.get("value");
      if (tag === "#let" || tag === "#state") {
        const id = stringProp(p, "id");
        if (scope.has(id)) throw Error("Duplicate binding");
        if (tag === "#state") {
          const setter = stringProp(p, "setter");
          if (setters.has(setter) || bindings.has(id)) throw Error();
          setters.set(setter, id);
          bindings.add(id);
          scope.set(id, state.get(id) ?? scalar(value));
        } else scope.set(id, value ?? null);
        continue;
      }
      if (tag === "#if") {
        result.push(
          ...walk(
            value ? node.children : node.alternate,
            new Map(scope),
            key,
            drawing,
            panel
          )
        );
        continue;
      }
      if (tag === "#each") {
        array(value).forEach((v, i) => {
          evaluator.spend(scope.size + 1);
          const local = new Map(scope);
          const id = stringProp(p, "id");
          if (id.startsWith("[")) {
            const items = array(v);
            id.slice(1, -1)
              .split(",")
              .forEach((name, k) => local.set(name, items[k] ?? null));
          } else local.set(id, v);
          local.set(stringProp(p, "index"), i);
          result.push(
            ...walk(node.children, local, key + "." + i, drawing, panel)
          );
        });
        continue;
      }
      if (tag === "#literal" || tag === "#value") {
        const text = String(scalar(value));
        if (
          text.trim() &&
          !(tag === "#literal" && text.trim() === "}" && nodes.at(-1) === node)
        )
          result.push(
            ...(tag === "#literal" && ["text", "item"].includes(parent)
              ? emphasis(text, key)
              : [{ tag: "literal", key, props: p, children: [] }])
          );
        continue;
      }
      if (drawing || tag === "svg") {
        if (drawing && tag === "svg") throw Error("Nested drawing");
        for (const axis of ["X", "Y"] as const) {
          const setter = props.get("drag" + axis);
          if (!setter) continue;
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
          if (
            typeof setter === "string" ||
            (setter.type !== "Identifier" && !mapped) ||
            events.click
          )
            throw Error("Invalid handle");
          const id = requireValue(
            setters.get(
              mapped
                ? mapped.name
                : setter.type === "Identifier"
                  ? setter.name
                  : ""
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
          if (low >= high || low < -100000 || high > 100000)
            throw Error("Invalid drag range");
          const valueAt = (expr: Expression, name: string, n: number) =>
            finite(evaluator.run(expr, new Map(scope).set(name, n)));
          let scale = 1,
            offset = 0;
          if (mapped?.value) {
            const a = valueAt(mapped.value, mapped.param, low),
              b = valueAt(mapped.value, mapped.param, high);
            if (a === b) throw Error("Invalid drag range");
            scale = (high - low) / (b - a);
            offset = low - a * scale;
          } else {
            // The handle may sit at a formula of the value, such as 50 + 12 * n.
            const position = ["c" + axis.toLowerCase(), axis.toLowerCase()]
              .map((name) => props.get(name))
              .find((x) => x !== undefined && typeof x !== "string");
            if (position && typeof position !== "string") {
              const a = valueAt(position, id, current),
                b = valueAt(position, id, current + 1);
              if (b !== a) {
                scale = b - a;
                offset = a - current * scale;
              }
            }
          }
          const ends = [(low - offset) / scale, (high - offset) / scale];
          const whole =
            Number.isInteger(current) &&
            ends.every((n) => Math.abs(n - Math.round(n)) < 1e-6);
          const min = whole ? Math.round(Math.min(...ends)) : Math.min(...ends),
            max = whole ? Math.round(Math.max(...ends)) : Math.max(...ends);
          if (current < min - 1e-6 || current > max + 1e-6)
            throw Error("Invalid drag range");
          events.drag ??= {};
          events.drag[axis === "X" ? "x" : "y"] = {
            id,
            min,
            max,
            value: current,
            scale,
            offset,
            whole,
          };
        }
        const attrs = drawingProps(tag, p);
        const children = walk(node.children, scope, key, true);
        if (
          tag === "text" || tag === "tspan"
            ? children.some((x) => x.tag !== "literal" && x.tag !== "tspan")
            : children.some((x) => !x.drawing) ||
              (tag !== "g" && tag !== "svg" && children.length)
        )
          throw Error("Invalid drawing content");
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
        const name = binding ?? stringProp(p, "id");
        if (!binding) {
          binding = panel ? "control:" + panel + ":" + name : name;
          if (bindings.has(binding) && !scope.has(name)) throw Error();
          bindings.add(binding);
        }
        const inherited = binding === name ? scope.get(name) : undefined;
        let initial = inherited ?? value;
        if (tag === "slider" || tag === "timeline") {
          if (tag === "timeline") {
            const duration = numberProp(p, "duration", 6000);
            if (duration < 250 || duration > 120000)
              throw Error("Invalid duration");
            p.set("duration", duration);
          }
          const min = numberProp(p, "min"),
            max = numberProp(p, "max"),
            step = numberProp(p, "step", 1);
          if (min >= max || step <= 0 || (max - min) / step > 1e6)
            throw Error("Slider range");
          const n = finite(
            state.get(binding) ?? inherited ?? numberProp(p, "value", min)
          );
          if (n < min || n > max) throw Error();
          initial = n;
        } else if (tag === "input") {
          initial = fieldValue(p, state.get(binding) ?? initial);
        } else if (tag === "toggle") {
          initial = state.get(binding) ?? initial ?? false;
          if (typeof initial !== "boolean") throw Error("Invalid toggle");
        } else {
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
            options.length > 24 ||
            options.length !== values.length ||
            options.some((x) => !String(x).trim()) ||
            new Set(options.map(String)).size !== options.length ||
            new Set(values).size !== values.length
          )
            throw Error("Invalid options");
          initial = scalar(state.get(binding) ?? initial ?? values[0]);
          if (!values.includes(initial)) {
            const matches = values.filter(
              (v, i) => String(v) === String(initial) || options[i] === initial
            );
            if (matches.length !== 1) throw Error("Unknown selection");
            initial = scalar(matches[0]);
          }
          p.set("options", options);
          p.set("values", values);
        }
        p.set("value", initial);
        scope.set(name, initial);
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
        const cols = array(p.get("columns"));
        const rows = array(p.get("rows"));
        cells += cols.length * (rows.length + 1);
        if (
          !cols.length ||
          cols.length > 16 ||
          cells > 1200 ||
          rows.some((r) => array(r).length !== cols.length)
        )
          throw Error();
      }
      const view: View = { tag, key, props: p, children, binding, ...events };
      if (tag === "button" && p.has("send")) view.send = stringProp(p, "send");
      if (tag === "heatmap") view.heatmap = heatmap(p);
      if (tag === "gantt") view.gantt = gantt(p);
      if (tag === "funnel") view.funnel = funnel(p);
      if (tag === "donut" || tag === "pie") {
        view.donut = donut(p);
        if (tag === "pie") view.donut.hole = p.get("hole") === true;
      }
      // A chart whose series is a pie or donut draws as a donut part.
      const ring = children.find(
        (x) =>
          x.tag === "series" &&
          ["pie", "donut", "doughnut"].includes(stringProp(x.props, "type", ""))
      );
      if (tag === "chart" && ring) {
        view.donut = donut(p, p.get("labels"), ring.props.get("data"));
        view.donut.hole = stringProp(ring.props, "type") !== "pie";
        result.push({ ...view, tag: "donut" });
        continue;
      }
      if (tag === "chart") {
        if (partial && !children.some((x) => x.tag === "series")) continue;
        const built = chart(view, scope);
        if (!built) {
          if (partial) continue;
          if (
            !nodes.some(
              (sibling) => sibling.tag === "metric" || sibling.tag === "table"
            )
          )
            throw Error("Series length");
          result.push({
            tag: "unavailable",
            key,
            props: new Map(),
            children: [],
          });
          continue;
        }
        view.chart = built;
        if (
          view.chart.rows.some(
            (r) => r.format === "usd" && hasScaleMismatch(question, r.data)
          )
        )
          suspect = true;
      }
      result.push(view);
    }
    return result;
  }
  // Models often reference a control in a headline before drawing the control.
  const initial: Scope = new Map();
  for (const node of card?.children ?? []) {
    if (!controls.has(node.tag)) continue;
    const id = node.props.get("id");
    if (
      typeof id !== "string" ||
      card?.children.some((n) => n.tag === "#state" && n.props.get("id") === id)
    )
      continue;
    const start =
      node.props.get("value") ??
      node.props.get("defaultValue") ??
      node.props.get("default") ??
      node.props.get("min");
    const options = node.props.get("values") ?? node.props.get("options");
    const first =
      typeof options !== "string" && options?.type === "ArrayExpression"
        ? options.elements[0]
        : undefined;
    const fallback =
      typeof start === "string"
        ? start
        : start?.type === "Literal"
          ? start.value
          : first?.type === "Literal"
            ? first.value
            : node.tag === "toggle"
              ? false
              : node.tag === "input" && node.props.get("type") !== "number"
                ? ""
                : undefined;
    if (
      typeof fallback === "number" ||
      typeof fallback === "boolean" ||
      typeof fallback === "string"
    ) {
      const numeric =
        node.tag === "slider" ||
        node.tag === "timeline" ||
        node.props.get("type") === "number";
      initial.set(
        id,
        state.get(id) ?? (numeric ? finite(Number(fallback)) : scalar(fallback))
      );
    }
    if (node.tag === "timeline")
      setters.set("set" + id.charAt(0).toUpperCase() + id.slice(1), id);
  }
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

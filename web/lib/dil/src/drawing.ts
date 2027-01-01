import { scalar, type Scope } from "./expressions";
import {
  MAX_COORDINATE,
  MAX_DRAWING_HEIGHT_RATIO,
  MAX_DRAWING_WIDTH_RATIO,
} from "./limits";

const shapes = new Set([
  "g",
  "path",
  "rect",
  "circle",
  "ellipse",
  "line",
  "polygon",
  "polyline",
  "text",
  "tspan",
]);
const coordinates = new Set(
  "x y x1 y1 x2 y2 cx cy r rx ry width height dx dy strokeWidth strokeDashoffset fontSize opacity fillOpacity strokeOpacity".split(
    " "
  )
);
const styles = new Map([
  ["textAnchor", ["start", "middle", "end"]],
  ["dominantBaseline", ["central", "middle", "auto", "hanging"]],
  ["strokeLinecap", ["round", "butt", "square"]],
  ["strokeLinejoin", ["round", "miter", "bevel"]],
  ["fontWeight", ["normal", "bold", "400", "500", "600", "700"]],
  ["fillRule", ["nonzero", "evenodd"]],
]);
function paint(value: string) {
  if (
    /^(?:none|currentColor|transparent|black|white|#(?:[a-f\d]{3,4}|[a-f\d]{6}|[a-f\d]{8}))$/i.test(
      value
    )
  )
    return value;
  if (/^(blue|purple|green|amber|magenta|red)$/.test(value))
    return "var(--theme-" + value + "-05)";
  if (value === "gray") return "var(--text-03)";
  throw Error("Invalid paint");
}

const nonnegative = new Set([
  "r",
  "rx",
  "ry",
  "width",
  "height",
  "strokeWidth",
  "fontSize",
]);
const pathArgs = new Map<string, number>([
  ["M", 2],
  ["L", 2],
  ["T", 2],
  ["H", 1],
  ["V", 1],
  ["Q", 4],
  ["S", 4],
  ["C", 6],
  ["A", 7],
  ["Z", 0],
] as const);
function coordinate(value: string) {
  const n = Number(value);
  if (!value.trim() || !Number.isFinite(n) || Math.abs(n) > MAX_COORDINATE)
    throw Error("Invalid coordinate");
  return n;
}
const number = /[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/gy;
// An arc's two flags are one digit each and need no separator: "0 0110 10".
const flag = /[01]/gy;
function numbers(raw: string, arc = false) {
  const values: number[] = [];
  const value = raw.trim();
  let i = 0;
  while (i < value.length) {
    const pattern = arc && [3, 4].includes(values.length % 7) ? flag : number;
    pattern.lastIndex = i;
    const match = pattern.exec(value);
    if (!match) throw Error("Invalid SVG number");
    values.push(coordinate(match[0]));
    i = pattern.lastIndex;
    while (/\s/.test(value.charAt(i))) i++;
    if (value[i] === ",") {
      i++;
      while (/\s/.test(value.charAt(i))) i++;
      if (i === value.length) throw Error("Trailing comma");
    }
  }
  return values;
}
function validatePath(value: string) {
  if (!/^\s*[Mm]/.test(value)) throw Error("Missing move");
  for (const m of value.matchAll(
    /([MmZzLlHhVvCcSsQqTtAa])([^MmZzLlHhVvCcSsQqTtAa]*)/g
  )) {
    const command = m[1]?.toUpperCase() ?? "";
    const size = pathArgs.get(command);
    const args = numbers(m[2] ?? "", command === "A");
    if (
      size === undefined ||
      (size === 0
        ? args.length !== 0
        : !args.length || args.length % size !== 0)
    )
      throw Error("Invalid path segment");
    if (command === "A")
      for (let i = 0; i < args.length; i += 7) {
        if ((args[i] ?? 0) < 0 || (args[i + 1] ?? 0) < 0)
          throw Error("Invalid arc");
      }
  }
}
const transforms = new Map([
  ["translate", [1, 2]],
  ["scale", [1, 2]],
  ["matrix", [6]],
  ["rotate", [1, 3]],
  ["skewX", [1]],
  ["skewY", [1]],
]);

// Build a fresh set of SVG properties. Never forward source props or URLs.
export function drawingProps(tag: string, props: Scope) {
  if (tag !== "svg" && !shapes.has(tag))
    throw Error("Unsupported drawing element");
  const out: Record<string, string | number> = {};
  if (tag === "svg") {
    const box = String(scalar(props.get("viewBox")))
      .trim()
      .split(/[\s,]+/)
      .map(Number);
    const [, , w, h] = box;
    if (
      box.length !== 4 ||
      box.some((x) => !Number.isFinite(x) || Math.abs(x) > MAX_COORDINATE) ||
      !w ||
      !h ||
      w < 1 ||
      h < 1 ||
      h / w > MAX_DRAWING_HEIGHT_RATIO ||
      w / h > MAX_DRAWING_WIDTH_RATIO
    )
      throw Error("Invalid viewBox");
    out.viewBox = box.join(" ");
  }
  for (const [raw, v] of props) {
    const name = raw.replace(/-([a-z])/g, (_, c: string) => c.toUpperCase());
    if (["label", "ariaLabel", "next", "viewBox"].includes(name)) continue;
    // Interaction and sizing belong to the renderer. Never forward model CSS.
    if (
      name === "cursor" ||
      name === "title" ||
      name === "description" ||
      name === "fontFamily" ||
      name === "role" ||
      (tag === "svg" && name === "xmlns")
    )
      continue;
    const value = String(scalar(v));
    if (
      name === "style" &&
      value
        .split(";")
        .every((part) =>
          /^(?:cursor:\s*(?:pointer|ew-resize|grab)|width:\s*100%|height:\s*auto)?$/.test(
            part.trim()
          )
        )
    )
      continue;
    if (tag === "svg" && (name === "width" || name === "height")) continue;
    if (name === "fill" || name === "stroke") out[name] = paint(value);
    else if (coordinates.has(name)) {
      const n = coordinate(value);
      if (
        (nonnegative.has(name) && n < 0) ||
        (name.toLowerCase().endsWith("opacity") && (n < 0 || n > 1))
      )
        throw Error("Invalid dimension");
      out[name] = n;
    } else if (styles.get(name)?.includes(value)) out[name] = value;
    else if (name === "d" && tag === "path") {
      validatePath(value);
      out.d = value;
    } else if (name === "points" || name === "strokeDasharray") {
      const args = numbers(value);
      if (
        name === "points"
          ? args.length % 2 !== 0 || args.length < (tag === "polygon" ? 6 : 2)
          : !args.length || args.some((n) => n < 0)
      )
        throw Error("Invalid geometry");
      out[name] = value;
    } else if (name === "transform") {
      let offset = 0;
      for (const m of value.matchAll(/([a-zA-Z]+)\(([^()]*)\)[ ,]*/g)) {
        if (
          m.index !== offset ||
          !transforms.get(m[1] ?? "")?.includes(numbers(m[2] ?? "").length)
        )
          throw Error("Invalid transform");
        offset += m[0].length;
      }
      if (!offset || offset !== value.length) throw Error("Invalid transform");
      out.transform = value;
    } else if (
      name === "style" ||
      /^(?:on|dangerously|href|xlink|src)/i.test(name)
    )
      throw Error("Unsupported drawing attribute: " + name);
    // Drop other presentation attributes. Only listed attributes reach the DOM.
  }
  return out;
}

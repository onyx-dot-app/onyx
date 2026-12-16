/**
 * @jest-environment jsdom
 */
import { readFileSync } from "node:fs";
import path from "node:path";
import morphdom from "morphdom";
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

interface Box {
  x: number;
  y: number;
  r: number;
  b: number;
}
interface Point {
  x: number;
  y: number;
}

function fixture(name: string): string {
  return readFileSync(
    path.join(__dirname, "__fixtures__", `${name}.svg`),
    "utf8"
  );
}

function draw(code: string) {
  window.dispatchEvent(
    new MessageEvent("message", {
      data: { type: "render", code, final: false },
      source: window,
    })
  );
}

function boxOf(rect: Element): Box {
  const value = (name: string) => Number(rect.getAttribute(name));
  return {
    x: value("x"),
    y: value("y"),
    r: value("x") + value("width"),
    b: value("y") + value("height"),
  };
}

// The corners of an orthogonal path: M, H, V and L only.
function corners(d: string): Point[] {
  const points: Point[] = [];
  for (const [, command, args] of d.matchAll(/([MHVL])([^MHVL]*)/g)) {
    const n = args!
      .trim()
      .split(/[\s,]+/)
      .map(Number);
    const last = points.at(-1) ?? { x: 0, y: 0 };
    if (command === "H") points.push({ x: n[0]!, y: last.y });
    else if (command === "V") points.push({ x: last.x, y: n[0]! });
    else points.push({ x: n[0]!, y: n[1]! });
  }
  return points;
}

// Whether an orthogonal segment runs through the inside of a box.
function through(p: Point, q: Point, box: Box): boolean {
  const [x1, x2] = [Math.min(p.x, q.x), Math.max(p.x, q.x)];
  const [y1, y2] = [Math.min(p.y, q.y), Math.max(p.y, q.y)];
  return x1 < box.r && x2 > box.x && y1 < box.b && y2 > box.y;
}

function touches(box: Box, p: Point): boolean {
  return (
    p.x >= box.x - 1 && p.x <= box.r + 1 && p.y >= box.y - 1 && p.y <= box.b + 1
  );
}

// The edges that run through a box that is not one of their ends.
function crossings(): string[] {
  const boxes = Array.from(document.querySelectorAll("svg rect"), boxOf).filter(
    (box) => box.r - box.x < 600
  );
  return Array.from(document.querySelectorAll<SVGPathElement>(".edge"))
    .map((edge) => corners(edge.getAttribute("d") ?? ""))
    .filter((points) =>
      points
        .slice(1)
        .some((q, i) =>
          boxes.some(
            (box) =>
              !touches(box, points[0]!) &&
              !touches(box, points.at(-1)!) &&
              through(points[i]!, q, box)
          )
        )
    )
    .map((points) => JSON.stringify(points));
}

const node = (id: string, x: number, y: number) =>
  `<g class="node" id="${id}"><rect x="${x}" y="${y}" width="120" height="56"/><text>${id}</text></g>`;

// The document's fonts, whose loads the test reports.
const fonts = new EventTarget();

beforeAll(() => {
  jest.spyOn(window, "postMessage").mockImplementation(() => {});
  Object.assign(window, {
    morphdom,
    matchMedia: () => ({ matches: true }),
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
  });
  Object.defineProperty(document, "fonts", {
    configurable: true,
    value: fonts,
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    secret: "frame-secret",
    theme: { mode: "light", variables: {} },
  });
});

test("a named edge routes around the box between its ends", () => {
  draw(
    `<svg viewBox="0 0 680 120">${node("a", 20, 30)}${node("m", 280, 30)}${node("b", 540, 30)}` +
      '<path class="edge" data-from="a" data-to="b"/></svg>'
  );
  const d = document.querySelector(".edge")!.getAttribute("d")!;
  const points = corners(d);
  expect(points[0]).toEqual({ x: 140, y: 58 });
  // It ends on the target's border, at the center of a side.
  expect([
    { x: 540, y: 58 },
    { x: 600, y: 30 },
    { x: 600, y: 86 },
  ]).toContainEqual(points.at(-1));
  expect(
    points.every(
      (p, i) => i === 0 || p.x === points[i - 1]!.x || p.y === points[i - 1]!.y
    )
  ).toBe(true);
  expect(crossings()).toEqual([]);
});

test("a named edge with a label gets the label beside its route", () => {
  draw(
    `<svg viewBox="0 0 680 120">${node("a", 20, 30)}${node("b", 400, 30)}` +
      '<path class="edge" data-from="a" data-to="b" data-label="HTTPS"/></svg>'
  );
  const label = document.querySelector(".edge-label")!;
  expect(label.textContent).toBe("HTTPS");
  expect(Number(label.getAttribute("x"))).toBe(270);
  expect(Number(label.getAttribute("y"))).toBeLessThan(58);
});

test("a hand-drawn edge through a box is rerouted around it", () => {
  draw(
    `<svg viewBox="0 0 680 120">${node("a", 20, 30)}${node("m", 280, 30)}${node("b", 540, 30)}` +
      '<path class="edge" d="M140 58 H540"/></svg>'
  );
  expect(document.querySelector(".edge")!.getAttribute("d")).not.toBe(
    "M140 58 H540"
  );
  expect(crossings()).toEqual([]);
});

test("a hand-drawn edge that runs clear of the boxes keeps its path", () => {
  draw(
    `<svg viewBox="0 0 680 120">${node("a", 20, 30)}${node("b", 280, 30)}` +
      '<path class="edge" d="M140 58 C200 20 220 100 280 58"/></svg>'
  );
  expect(document.querySelector(".edge")!.getAttribute("d")).toBe(
    "M140 58 C200 20 220 100 280 58"
  );
});

test("a quadratic edge that clears a box keeps its path", () => {
  draw(
    '<svg viewBox="-60 0 320 140">' +
      '<rect x="-40" y="80" width="40" height="40"/>' +
      '<rect x="90" y="15" width="20" height="20"/>' +
      '<rect x="200" y="80" width="40" height="40"/>' +
      '<path class="edge" d="M0 100 Q100 0 200 100"/></svg>'
  );
  expect(document.querySelector(".edge")!.getAttribute("d")).toBe(
    "M0 100 Q100 0 200 100"
  );
});

test("a named edge from a box back to itself loops out of its side", () => {
  draw(
    `<svg viewBox="0 0 680 120">${node("a", 20, 30)}` +
      '<path class="edge" data-from="a" data-to="a" data-label="retry"/></svg>'
  );
  expect(document.querySelector(".edge")!.getAttribute("d")).toBe(
    "M140 44 H164 V72 H140"
  );
  expect(document.querySelector(".edge-label")!.textContent).toBe("retry");
});

test("while the model writes, an edge waits for both of its boxes", () => {
  draw(
    `<svg viewBox="0 0 680 120">${node("a", 20, 30)}${node("c", 280, 30)}` +
      '<path class="edge" id="ready" data-from="a" data-to="c"/>' +
      '<path class="edge" id="waiting" data-from="a" data-to="b" data-label="later"/></svg>'
  );
  expect(document.getElementById("ready")!.getAttribute("d")).toBe(
    "M140 58 H280"
  );
  expect(document.getElementById("waiting")!.hasAttribute("d")).toBe(false);
  expect(document.querySelector(".edge-label")).toBeNull();
});

test("the edge that ran through a box in QA runs around it", () => {
  draw(fixture("flow-through-box"));
  expect(crossings()).toEqual([]);
});

// Whether two orthogonal segments cross inside both.
function cross(p: Point, q: Point, r: Point, t: Point): boolean {
  const horizontal = (a: Point, b: Point) => a.y === b.y;
  if (horizontal(p, q) === horizontal(r, t)) return false;
  const [h1, h2, v1, v2] = horizontal(p, q) ? [p, q, r, t] : [r, t, p, q];
  const x = v1.x,
    y = h1.y;
  return (
    x > Math.min(h1.x, h2.x) &&
    x < Math.max(h1.x, h2.x) &&
    y > Math.min(v1.y, v2.y) &&
    y < Math.max(v1.y, v2.y)
  );
}

test("the rerouted edge in QA crosses no other edge", () => {
  const code = fixture("flow-through-box");
  draw(code);
  const drawn = Array.from(
    code.matchAll(/<path class="edge" d="([^"]+)"/g),
    ([, d]) => d
  );
  const edges = Array.from(document.querySelectorAll(".edge"), (edge) =>
    edge.getAttribute("d")!
  );
  const rerouted = edges.filter((d) => !drawn.includes(d));
  expect(rerouted).toHaveLength(1);
  const route = corners(rerouted[0]!);
  const others = edges.filter((d) => d !== rerouted[0]).map(corners);
  const crossings = route.slice(1).flatMap((q, i) =>
    others.flatMap((other) =>
      other
        .slice(1)
        .filter((t, j) => cross(route[i]!, q, other[j]!, t))
        .map(() => "crossing")
    )
  );
  expect(crossings).toEqual([]);
});

test("ramp boxes and an arrow line that runs through one route like nodes and edges", () => {
  const box = (ramp: string, x: number) =>
    `<g class="c-${ramp}"><rect x="${x}" y="30" width="120" height="56" rx="4"/><text class="th" x="${x + 60}" y="58">${ramp}</text></g>`;
  draw(
    `<svg viewBox="0 0 680 120">${box("teal", 20)}${box("gray", 280)}${box("coral", 540)}` +
      '<line class="arr" x1="140" y1="58" x2="540" y2="58"/></svg>'
  );
  const line = document.querySelector("line")!;
  expect(line.getAttribute("display")).toBe("none");
  const route = document.querySelector("path[data-onyx-route]")!;
  expect(route.classList.contains("arr")).toBe(true);
  expect(crossings()).toEqual([]);
  const points = corners(route.getAttribute("d")!);
  const middle = { x: 280, y: 30, r: 400, b: 86 };
  expect(points.slice(1).some((q, i) => through(points[i]!, q, middle))).toBe(
    false
  );
});

test("a panel around the boxes is not a box: an edge through a box inside it is rerouted", () => {
  draw(
    '<svg viewBox="0 0 760 200"><rect class="panel" x="20" y="20" width="720" height="160"/>' +
      '<g id="a"><rect x="40" y="70" width="120" height="56"/><text x="100" y="100">A</text></g>' +
      '<g id="m"><rect x="320" y="70" width="120" height="56"/><text x="380" y="100">M</text></g>' +
      '<g id="b"><rect x="600" y="70" width="120" height="56"/><text x="660" y="100">B</text></g>' +
      '<path class="edge" d="M160 98 H600"/></svg>'
  );
  expect(document.querySelector(".edge")!.getAttribute("d")).not.toBe(
    "M160 98 H600"
  );
  expect(crossings()).toEqual([]);
  // The panel keeps its place and size.
  expect(document.querySelector(".panel")!.getAttribute("width")).toBe("720");
});

test("edges that meet one side of a box each get their own port", () => {
  draw(
    '<svg viewBox="0 0 680 220">' +
      '<g class="node" id="cdn"><rect x="260" y="20" width="160" height="56"/></g>' +
      '<g class="node" id="lb"><rect x="490" y="20" width="160" height="56"/></g>' +
      '<g class="node" id="app1"><rect x="260" y="126" width="160" height="56"/></g>' +
      '<g class="node" id="app2"><rect x="490" y="126" width="160" height="56"/></g>' +
      '<path class="edge" data-from="cdn" data-to="lb"/>' +
      '<path class="edge" data-from="lb" data-to="app1"/>' +
      '<path class="edge" data-from="lb" data-to="app2"/></svg>'
  );
  const routes = Array.from(document.querySelectorAll(".edge"), (edge) =>
    corners(edge.getAttribute("d") ?? "")
  );
  const ends = routes.flatMap((points) => [points[0]!, points.at(-1)!]);
  ends.forEach((p, i) =>
    ends.slice(i + 1).forEach((q) => {
      expect(Math.hypot(p.x - q.x, p.y - q.y)).toBeGreaterThan(8);
    })
  );
  // The straight edges between aligned boxes stay straight.
  expect(routes[0]).toHaveLength(2);
  expect(routes[2]).toHaveLength(2);
});

test("a font that loads after the layout lays the drawing out again", () => {
  document.dispatchEvent(new Event("DOMContentLoaded"));
  draw(
    `<svg viewBox="0 0 680 120">${node("a", 20, 30)}${node("b", 400, 30)}` +
      '<path class="edge" data-from="a" data-to="b"/></svg>'
  );
  // The drawing changed after its layout, as text does when its font loads.
  document.getElementById("b")!.querySelector("rect")!.setAttribute("x", "500");
  fonts.dispatchEvent(new Event("loadingdone"));
  expect(document.querySelector(".edge")!.getAttribute("d")).toBe(
    "M140 58 H500"
  );
});

test("a label of an edge inside a zone around its boxes stays beside its edge", () => {
  draw(
    '<svg viewBox="0 0 680 220"><rect class="zone" x="20" y="20" width="640" height="180"/>' +
      '<g class="node" id="a"><rect x="60" y="80" width="160" height="56"/></g>' +
      '<g class="node" id="b"><rect x="460" y="80" width="160" height="56"/></g>' +
      '<path class="edge" data-from="a" data-to="b" data-label="calls"/></svg>'
  );
  const label = document.querySelector("text[data-onyx-label]")!;
  const y = Number(label.getAttribute("y"));
  // The edge runs at y 108; the label sits just beside it, inside the zone.
  expect(Math.abs(y - 108)).toBeLessThanOrEqual(14);
});

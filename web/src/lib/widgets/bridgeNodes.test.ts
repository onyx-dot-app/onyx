/**
 * @jest-environment jsdom
 */
import morphdom from "morphdom";
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

function fromParent(data: unknown) {
  window.dispatchEvent(new MessageEvent("message", { data, source: window }));
}

// The texts' places, as [x, y] with y to one decimal.
function positions(): number[][] {
  return Array.from(document.querySelectorAll(".node > text"), (text) => [
    Number(text.getAttribute("x")),
    Math.round(Number(text.getAttribute("y")) * 10) / 10,
  ]);
}

// The model moved the box up 6px and left its texts at the old place.
const node = (texts: string) =>
  '<svg viewBox="0 0 680 300"><g class="node tone-3" transform="translate(10 0)">' +
  `<rect x="60" y="120" width="160" height="56"/>${texts}</g></svg>`;

test("centers each diagram node's texts in its box, after every render", () => {
  jest.spyOn(window, "postMessage").mockImplementation(() => {});
  Object.assign(window, {
    morphdom,
    matchMedia: () => ({ matches: true }),
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    secret: "frame-secret",
    theme: { mode: "light", variables: {} },
  });

  // While it streams, the name alone sits at the box's center.
  fromParent({
    type: "render",
    code: node('<text x="100" y="152">Postgres</text>'),
    final: false,
  });
  expect(positions()).toEqual([[140, 148]]);

  // Name and note sit 9.1px above and below the center, from 14px and
  // 12px type, again on the final render.
  fromParent({
    type: "render",
    code: node(
      '<text x="140" y="152">Postgres</text><text x="140" y="170">Primary data</text>'
    ),
    final: true,
  });
  expect(positions()).toEqual([
    [140, 138.9],
    [140, 157.1],
  ]);
});

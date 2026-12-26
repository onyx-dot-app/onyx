/**
 * @jest-environment jsdom
 */
import morphdom from "morphdom";
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

beforeAll(() => {
  jest.spyOn(window, "postMessage").mockImplementation(() => {});
  Object.assign(window, {
    morphdom,
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    secret: "frame-secret",
    theme: { mode: "light", variables: {} },
  });
});

test("a clickable part of a drawing takes the focus, and Enter or Space clicks it", () => {
  window.dispatchEvent(
    new MessageEvent("message", {
      data: {
        type: "render",
        code: '<svg viewBox="0 0 100 50"><g class="node" id="n" onclick="pick()"><rect width="40" height="20"/></g><g id="plain"></g></svg>',
        final: true,
      },
      source: window,
    })
  );
  const node = document.getElementById("n")!;
  expect(node).toHaveAttribute("tabindex", "0");
  expect(node).toHaveAttribute("role", "button");
  expect(document.getElementById("plain")).not.toHaveAttribute("tabindex");
  node.focus();
  expect(document.activeElement).toBe(node);
  // jsdom runs no inline handler on SVG, so a listener counts the clicks.
  let clicks = 0;
  node.addEventListener("click", () => clicks++);
  for (const key of ["Enter", " ", "a"])
    node.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));
  expect(clicks).toBe(2);
});

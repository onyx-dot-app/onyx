/**
 * @jest-environment jsdom
 */
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

test("a live document whose morph library did not load reports an error once", () => {
  const posted = jest.fn();
  jest.spyOn(window, "postMessage").mockImplementation(posted);
  Object.assign(window, {
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    secret: "frame-secret",
    theme: { mode: "light", variables: {} },
  });
  for (const final of [false, true]) {
    window.dispatchEvent(
      new MessageEvent("message", {
        data: { type: "render", code: "<p>Rev</p>", final },
        source: window,
      })
    );
  }
  expect(posted.mock.calls).toEqual([
    [{ secret: "frame-secret", type: "error" }, "*"],
  ]);
  expect(document.body.innerHTML).toBe("");
});

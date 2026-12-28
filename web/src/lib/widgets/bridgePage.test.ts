/**
 * @jest-environment jsdom
 */
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

test("a hosted page scrolls inside its frame and reports no size", () => {
  const posted = jest.fn();
  jest.spyOn(window, "postMessage").mockImplementation(posted);
  Object.assign(window, {
    matchMedia: () => ({ matches: true }),
    ResizeObserver: class {
      observe() {}
    },
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    page: true,
    secret: "frame-secret",
    theme: { mode: "light", variables: {} },
  });
  document.dispatchEvent(new Event("DOMContentLoaded"));
  expect(document.documentElement.style.overflowY).toBe("auto");
  expect(posted).toHaveBeenCalledWith(
    { secret: "frame-secret", type: "ready" },
    "*"
  );
  expect(posted).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: "size" }),
    "*"
  );
});

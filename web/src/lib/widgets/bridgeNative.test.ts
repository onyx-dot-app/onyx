/**
 * @jest-environment jsdom
 */
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

test("the native bridge keeps the original transport and serializer", () => {
  jest.useFakeTimers();
  const post = jest.fn();
  const handler = { postMessage: post };
  const intercepted = jest.fn();
  Object.assign(window, {
    webkit: { messageHandlers: { ReactNativeWebView: handler } },
    ReactNativeWebView: { postMessage: intercepted },
    ResizeObserver: class {
      observe() {}
    },
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    native: true,
    secret: "frame-secret",
    theme: { mode: "light", variables: {} },
  });
  for (const name of ["alert", "confirm", "prompt", "print"]) {
    expect(Object.getOwnPropertyDescriptor(window, name)).toMatchObject({
      configurable: false,
      writable: false,
    });
  }
  expect(window.confirm()).toBe(false);
  expect(window.prompt()).toBeNull();
  handler.postMessage = intercepted;
  const serializer = jest
    .spyOn(JSON, "stringify")
    .mockImplementation(intercepted);
  try {
    jest.advanceTimersByTime(1000);
  } finally {
    serializer.mockRestore();
    jest.useRealTimers();
  }
  expect(intercepted).not.toHaveBeenCalled();
  expect(post).toHaveBeenCalledWith(
    JSON.stringify({ secret: "frame-secret", type: "alive" })
  );
  for (const target of [document, window]) {
    document.documentElement.style.removeProperty("--color-text");
    target.dispatchEvent(
      new MessageEvent("message", {
        data: JSON.stringify({
          type: "theme",
          mode: "dark",
          variables: { "--color-text": "#eee" },
        }),
      })
    );
    expect(
      document.documentElement.style.getPropertyValue("--color-text")
    ).toBe("#eee");
  }
});

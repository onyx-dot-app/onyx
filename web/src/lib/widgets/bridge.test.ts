/**
 * @jest-environment jsdom
 */
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

interface OnyxApi {
  theme: { mode: string; variables: Record<string, string> };
  onThemeChange(callback: (theme: unknown) => void): void;
  sendPrompt(text: unknown): void;
}

// In a test window, the frame's parent is the window itself.
const posted = jest.fn();
const onyx = () => (window as unknown as { onyx: OnyxApi }).onyx;

beforeAll(() => {
  Object.assign(window, {
    RTCPeerConnection: class {},
    RTCDataChannel: class {},
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
  });
  // The bridge runs as the frame's first script.
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    mode: "light",
    variables: { "--color-text": "#000000" },
  });
});

beforeEach(() => {
  posted.mockReset();
  jest.spyOn(window, "postMessage").mockImplementation(posted);
});

test("removes WebRTC before the visual's code runs", () => {
  expect("RTCPeerConnection" in window).toBe(false);
  expect("RTCDataChannel" in window).toBe(false);
});

test("says ready and sends its size once the document loads", () => {
  document.dispatchEvent(new Event("DOMContentLoaded"));
  expect(posted).toHaveBeenCalledWith({ type: "ready" }, "*");
  expect(posted).toHaveBeenCalledWith(
    { type: "size", height: expect.any(Number) },
    "*"
  );
});

test("sendPrompt only posts the text to the chat page", () => {
  onyx().sendPrompt(42);
  expect(posted).toHaveBeenCalledWith({ type: "prompt", text: "42" }, "*");
});

test("reports uncaught errors and rejections", () => {
  window.dispatchEvent(
    new ErrorEvent("error", { error: new Error("Chart is not defined") })
  );
  const rejection = new Event("unhandledrejection");
  Object.assign(rejection, { reason: "no data" });
  window.dispatchEvent(rejection);
  expect(posted).toHaveBeenCalledWith(
    { type: "error", message: "Chart is not defined" },
    "*"
  );
  expect(posted).toHaveBeenCalledWith(
    { type: "error", message: "no data" },
    "*"
  );
});

test("applies a theme from the chat page and calls the visual back", () => {
  expect(onyx().theme).toEqual({
    mode: "light",
    variables: { "--color-text": "#000000" },
  });
  const callback = jest.fn();
  onyx().onThemeChange(callback);
  const theme = { mode: "dark", variables: { "--color-text": "#ffffff" } };

  // A message from anywhere but the chat page changes nothing.
  window.dispatchEvent(
    new MessageEvent("message", { data: { type: "theme", ...theme } })
  );
  expect(callback).not.toHaveBeenCalled();

  window.dispatchEvent(
    new MessageEvent("message", {
      data: { type: "theme", ...theme },
      source: window,
    })
  );
  const root = document.documentElement;
  expect(root.style.getPropertyValue("--color-text")).toBe("#ffffff");
  expect(root.getAttribute("data-theme")).toBe("dark");
  expect(root.style.colorScheme).toBe("dark");
  expect(callback).toHaveBeenCalledWith(theme);
  expect(onyx().theme).toEqual(theme);
});

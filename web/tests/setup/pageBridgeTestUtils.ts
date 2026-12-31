import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

/** A saved data request, or a call of a data request, as the bridge posts
 * it to the Onyx page. */
export interface PostedDataRequest {
  secret: string;
  type: string;
  id: number;
  name?: string;
  json?: string;
  revision?: number | null;
}

type Listener = (event: object) => void;

/**
 * Runs the frame's bridge for a hosted page in the test window, which is its
 * own parent and so also the Onyx page. The bridge acts only on events that
 * the browser made, so `press` and `deliver` call its own listeners.
 */
export function startPageBridge(secret: string, invalidRequest?: string) {
  const posted = jest.fn();
  jest.spyOn(window, "postMessage").mockImplementation(posted);
  const listeners: Record<string, Listener | undefined> = {};
  const listen = window.addEventListener.bind(window);
  const added = jest
    .spyOn(window, "addEventListener")
    .mockImplementation((type, listener, options) => {
      // SAFETY: the bridge adds functions, which take the event.
      listeners[type] ??= listener as Listener;
      listen(type, listener, options);
    });
  Object.assign(window, {
    ResizeObserver: class {
      observe() {}
    },
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    page: true,
    secret,
    invalidRequest,
    theme: { mode: "light", variables: {} },
  });
  added.mockRestore();

  return {
    /** A click of the person in the page. */
    press() {
      listeners.pointerdown?.({ isTrusted: true });
    },
    /** The saved data requests and the calls of data requests that the
     * bridge posted since the last call. */
    sent(): PostedDataRequest[] {
      const requests = posted.mock.calls
        .map(([message]): PostedDataRequest => message)
        .filter(
          (message) =>
            message.type.endsWith("Data") || message.type === "runRequest"
        );
      posted.mockClear();
      return requests;
    },
    /** A message as the browser delivers it from `source`: a real event that
     * reads as trusted, which is the one thing a script cannot give it. */
    deliver(data: object, source: Window = window) {
      const event = new MessageEvent("message", { data, source });
      listeners.message?.(
        new Proxy(event, {
          get: (target, key) =>
            // SAFETY: the bridge reads only the event's own keys.
            key === "isTrusted" ? true : target[key as keyof MessageEvent],
        })
      );
    },
  };
}

import "@testing-library/jest-dom";
import type { RenderHookOptions, RenderOptions } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { TextEncoder, TextDecoder, format } from "util";

// Tell React 18+ this is a test environment where act() is available
// This suppresses "not configured to support act(...)" warnings
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

global.TextEncoder = TextEncoder as any;
global.TextDecoder = TextDecoder as any;

// Radix tooltips need a TooltipProvider, which the app mounts once at its
// root. Every render gets one here, with no open delay, so a hover opens the
// tooltip inside the act() that wraps it instead of on a later timer. A
// test's own provider sits inside it and takes precedence.
// `@opal/navigation` reads the router and the URL from its provider, which the
// app also mounts once at its root.
jest.mock("@testing-library/react", () => {
  const actual = jest.requireActual<typeof import("@testing-library/react")>(
    "@testing-library/react"
  );
  const { createElement } = jest.requireActual<typeof import("react")>("react");
  const { Provider } = jest.requireActual<
    typeof import("@radix-ui/react-tooltip")
  >("@radix-ui/react-tooltip");
  type TooltipProviderProps =
    import("@radix-ui/react-tooltip").TooltipProviderProps;
  function appWrapper(Inner: RenderOptions["wrapper"]) {
    // Here, so that it reads a test's own `next/navigation` mock.
    const { NavigationProvider } = jest.requireActual<
      typeof import("@opal/navigation/components")
    >("@opal/navigation/components");
    return function Wrapper({ children }: { children: ReactNode }) {
      // SAFETY: children go in createElement's third argument.
      const providerProps = { delayDuration: 0 } as TooltipProviderProps;
      return createElement(
        NavigationProvider,
        null,
        createElement(
          Provider,
          providerProps,
          Inner ? createElement(Inner, null, children) : children
        )
      );
    };
  }
  function render(ui: ReactElement, options?: RenderOptions) {
    return actual.render(ui, {
      ...options,
      wrapper: appWrapper(options?.wrapper),
    });
  }
  function renderHook<Result, Props>(
    hook: (props: Props) => Result,
    options?: RenderHookOptions<Props>
  ) {
    return actual.renderHook(hook, {
      ...options,
      wrapper: appWrapper(options?.wrapper),
    });
  }
  return { ...actual, render, renderHook };
});

// Every link and navigation goes through `@opal/navigation`, which reads the
// app router; see mocks/nextNavigation.ts.
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("next/navigation")>("next/navigation"),
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
}));

// Only set up browser-specific mocks if we're in a jsdom environment
if (typeof window !== "undefined") {
  require("whatwg-fetch");

  global.BroadcastChannel = class BroadcastChannel {
    constructor(public name: string) {}
    postMessage() {}
    close() {}
    addEventListener() {}
    removeEventListener() {}
    dispatchEvent() {
      return true;
    }
  } as any;

  // Mock window.matchMedia for responsive components. jsdom runs no
  // animations, so motion is reduced: Presence swaps without waiting for
  // animation events that never fire.
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: jest.fn().mockImplementation((query) => ({
      matches: query === "(prefers-reduced-motion: reduce)",
      media: query,
      onchange: null,
      addListener: jest.fn(), // deprecated
      removeListener: jest.fn(), // deprecated
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
      dispatchEvent: jest.fn(),
    })),
  });

  global.IntersectionObserver = class IntersectionObserver {
    constructor() {}
    disconnect() {}
    observe() {}
    takeRecords() {
      return [];
    }
    unobserve() {}
  } as any;

  global.ResizeObserver = class ResizeObserver {
    constructor() {}
    disconnect() {}
    observe() {}
    unobserve() {}
  } as any;

  global.scrollTo = jest.fn();

  // jsdom has no CSS.supports. A browser that does not know a feature
  // answers false.
  if (typeof CSS === "undefined") {
    Object.defineProperty(globalThis, "CSS", {
      configurable: true,
      writable: true,
      value: {},
    });
  }
  Object.defineProperty(CSS, "supports", {
    configurable: true,
    writable: true,
    value: jest.fn(() => false),
  });

  // jsdom has no canvas: its getContext logs "Not implemented". A null
  // context is what a browser without the context type returns.
  HTMLCanvasElement.prototype.getContext = jest.fn(
    () => null
  ) as typeof HTMLCanvasElement.prototype.getContext;
}

// Muted lines are not test output:
// - Toasts log every message by design (see opal's toast store); tests assert
//   toasts through the DOM.
// - Radix's compose-refs updates state during unmount, in React's commit
//   phase, so React reports that the environment does not support act().
const MUTED_CONSOLE_MESSAGES = [
  "[Toast]",
  "The current testing environment is not configured to support act",
] as const;

const unexpectedConsoleCalls: string[] = [];
const consoleMethods = ["log", "info", "warn", "error"] as const;
const consoleWrappers = new Map<
  (typeof consoleMethods)[number],
  (...args: unknown[]) => void
>();

for (const method of consoleMethods) {
  const original = console[method];
  const wrapper = (...args: unknown[]) => {
    const first = typeof args[0] === "string" ? args[0] : "";
    if (MUTED_CONSOLE_MESSAGES.some((message) => first.startsWith(message))) {
      return;
    }
    if (method === "warn" || method === "error") {
      unexpectedConsoleCalls.push(
        `console.${method}: ${format(...args).split("\n")[0]}`
      );
    }
    original.apply(console, args);
  };
  consoleWrappers.set(method, wrapper);
  console[method] = wrapper;
}

// Each test starts with the guarded console, even when an earlier test failed
// before it restored its spy. The earlier test's own teardown still runs
// against its spy.
beforeEach(() => {
  for (const [method, wrapper] of consoleWrappers) console[method] = wrapper;
});

// Network access in a test is a missing mock. Each test mocks the requests
// it makes (jest.spyOn(global, "fetch"), a jest.fn() fetch, or a mocked API
// module); any other fetch or XMLHttpRequest fails the test.
const unmockedRequests: string[] = [];

function rejectUnmockedFetch(
  input: RequestInfo | URL,
  init?: RequestInit
): Promise<Response> {
  const [inputMethod, url] =
    typeof input === "string"
      ? ["GET", input]
      : input instanceof URL
        ? ["GET", input.href]
        : [input.method, input.url];
  const request = `${init?.method ?? inputMethod} ${url}`;
  unmockedRequests.push(request);
  return Promise.reject(new TypeError(`Unmocked fetch in test: ${request}`));
}

global.fetch = rejectUnmockedFetch;
if (typeof window !== "undefined") {
  window.fetch = rejectUnmockedFetch;

  const xhrRequests = new WeakMap<XMLHttpRequest, string>();
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (
    this: XMLHttpRequest,
    ...args: [string, string | URL, ...unknown[]]
  ) {
    xhrRequests.set(this, `${args[0]} ${String(args[1])}`);
    Reflect.apply(open, this, args);
  };
  XMLHttpRequest.prototype.send = function (this: XMLHttpRequest) {
    const request = xhrRequests.get(this) ?? "XMLHttpRequest";
    unmockedRequests.push(request);
    throw new TypeError(`Unmocked XMLHttpRequest in test: ${request}`);
  };

  // RTL registers its cleanup afterEach on import. Importing it here puts
  // that cleanup first, so output during unmount counts for its own test.
  require("@testing-library/react");
}

function failOnLeaks(): void {
  const requests = unmockedRequests.splice(0);
  const calls = unexpectedConsoleCalls.splice(0);
  const problems = [
    ...requests.map((request) => `unmocked request: ${request}`),
    ...calls,
  ];
  if (problems.length > 0) {
    throw new Error(
      `The test made unmocked requests or wrote unexpected console output:\n${problems.join("\n")}`
    );
  }
}

afterEach(failOnLeaks);
afterAll(failOnLeaks);

import "@testing-library/jest-dom";
import type { RenderOptions } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import path from "path";
import { TextEncoder, TextDecoder } from "util";
import { CONSOLE_OUTPUT_ALLOWLIST } from "@tests/setup/consoleAllowlist";

// Tell React 18+ this is a test environment where act() is available
// This suppresses "not configured to support act(...)" warnings
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

// Polyfill TextEncoder/TextDecoder (required for some libraries)
global.TextEncoder = TextEncoder as any;
global.TextDecoder = TextDecoder as any;

// Radix tooltips need a TooltipProvider, which the app mounts once at its
// root. Every render gets one here; a test's own provider (e.g. with
// delayDuration={0}) sits inside it and takes precedence.
jest.mock("@testing-library/react", () => {
  const actual = jest.requireActual<typeof import("@testing-library/react")>(
    "@testing-library/react"
  );
  const { createElement } = jest.requireActual<typeof import("react")>("react");
  const { Provider } = jest.requireActual<
    typeof import("@radix-ui/react-tooltip")
  >("@radix-ui/react-tooltip");
  function render(ui: ReactElement, options?: RenderOptions) {
    const Inner = options?.wrapper;
    function Wrapper({ children }: { children: ReactNode }) {
      return createElement(
        Provider,
        null,
        Inner ? createElement(Inner, null, children) : children
      );
    }
    return actual.render(ui, { ...options, wrapper: Wrapper });
  }
  return { ...actual, render };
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
  // Polyfill Headers, Request and Response for jsdom. `fetch` itself is
  // replaced below.
  jest.requireActual("whatwg-fetch");

  // Tests never reach the network. An unmocked request fails at once and fails
  // the test through the console guard below.
  global.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    const request = input instanceof Request ? input : null;
    const method = init?.method ?? request?.method ?? "GET";
    const url = request?.url ?? String(input);
    console.error(
      `Unmocked fetch: ${method} ${url}. Mock it, for example with jest.spyOn(global, "fetch").`
    );
    return Promise.reject(new TypeError("Network request failed"));
  }) as typeof fetch;

  // Mock BroadcastChannel for JSDOM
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

  // Mock IntersectionObserver
  global.IntersectionObserver = class IntersectionObserver {
    constructor() {}
    disconnect() {}
    observe() {}
    takeRecords() {
      return [];
    }
    unobserve() {}
  } as any;

  // Mock ResizeObserver
  global.ResizeObserver = class ResizeObserver {
    constructor() {}
    disconnect() {}
    observe() {}
    unobserve() {}
  } as any;

  // Mock window.scrollTo
  global.scrollTo = jest.fn();
}

// Console guard: a test fails when it writes an error or a warning that it does
// not expect. A test that expects one mocks the console method, for example
// `jest.spyOn(console, "error").mockImplementation(() => {})`.
//
// Radix UI's compose-refs package triggers state updates during component unmount
// which causes React to emit "not configured to support act" warnings. This happens
// because the updates occur in React's commit phase, outside of any act() boundary.
// The IS_REACT_ACT_ENVIRONMENT flag doesn't help because jsdom's globalThis is set
// up before our setup file runs.
const SUPPRESSED_MESSAGES = [
  "The current testing environment is not configured to support act",
] as const;

// Every toast also goes to the console. Tests assert on the toast instead.
const TOAST_PREFIX = "[Toast]";

const unexpectedConsoleCalls: string[] = [];

function formatConsoleArgument(argument: unknown): string {
  if (typeof argument === "string") return argument;
  if (argument instanceof Error) return argument.stack ?? argument.message;
  try {
    return JSON.stringify(argument);
  } catch {
    return String(argument);
  }
}

for (const method of ["error", "warn", "log", "info"] as const) {
  const original = console[method];
  console[method] = (...args: unknown[]) => {
    const first = args[0];
    if (typeof first === "string") {
      if (first.startsWith(TOAST_PREFIX)) return;
      if (SUPPRESSED_MESSAGES.some((message) => first.includes(message))) {
        return;
      }
    }
    if (method === "error" || method === "warn") {
      unexpectedConsoleCalls.push(
        `console.${method}: ${args.map(formatConsoleArgument).join(" ")}`
      );
    }
    original.call(console, ...args);
  };
}

const webRoot = path.resolve(__dirname, "../..");

afterEach(() => {
  const calls = unexpectedConsoleCalls.splice(0);
  if (calls.length === 0) return;
  const testPath = expect.getState().testPath ?? "";
  if (CONSOLE_OUTPUT_ALLOWLIST.has(path.relative(webRoot, testPath))) return;
  throw new Error(
    [
      "The test wrote unexpected console output. Fix the cause, or mock the console method if the test expects it.",
      ...calls,
    ].join("\n\n")
  );
});

import React, { ReactElement } from "react";
import {
  act,
  render,
  renderHook,
  RenderHookOptions,
  RenderOptions,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SWRConfig, type SWRConfiguration } from "swr";
import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import { NextIntlClientProvider } from "next-intl";
import englishMessages from "@/i18n/messages/en.json";
import { DEFAULT_SETTINGS } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
export { makeProvider } from "./llmProviderTestUtils";
export {
  makeConnectorRow,
  makeConnectorsPage,
} from "./indexingConnectorTestUtils";

/**
 * Custom render function that wraps components with common providers
 * used throughout the Onyx application.
 */

interface AllProvidersProps {
  children: React.ReactNode;
  swrConfig?: SWRConfiguration;
}

/**
 * Wrapper component that provides all necessary context providers for tests.
 * Customize this as needed when you discover more global providers in the app.
 */
function AllTheProviders({ children, swrConfig = {} }: AllProvidersProps) {
  return (
    <SWRConfig
      value={{
        // Disable deduping in tests to ensure each test gets fresh data
        dedupingInterval: 0,
        // Use a Map instead of cache to avoid state leaking between tests
        provider: () => new Map(),
        // Disable error retries in tests for faster failures
        shouldRetryOnError: false,
        ...swrConfig,
        // Serve app settings without a request. `useSettings` does not
        // revalidate cached data, so it never fetches them.
        fallback: {
          [SWR_KEYS.settings]: {
            ...DEFAULT_SETTINGS,
            ee_features_enabled: false,
          },
          ...swrConfig.fallback,
        },
      }}
    >
      <NextIntlClientProvider
        locale="en"
        messages={englishMessages}
        timeZone="UTC"
      >
        <TooltipPrimitive.Provider delayDuration={0}>
          {children}
        </TooltipPrimitive.Provider>
      </NextIntlClientProvider>
    </SWRConfig>
  );
}

interface CustomRenderOptions extends Omit<RenderOptions, "wrapper"> {
  swrConfig?: SWRConfiguration;
}

/**
 * Custom render function that wraps the component with all providers.
 * Use this instead of @testing-library/react's render in your tests.
 *
 * @example
 * import { render, screen } from '@tests/setup/test-utils';
 *
 * test('renders component', () => {
 *   render(<MyComponent />);
 *   expect(screen.getByText('Hello')).toBeInTheDocument();
 * });
 *
 * @example
 * // With custom SWR config to mock API responses
 * render(<MyComponent />, {
 *   swrConfig: {
 *     fallback: {
 *       '/api/credentials': mockCredentials,
 *     },
 *   },
 * });
 */
const customRender = (
  ui: ReactElement,
  { swrConfig, ...options }: CustomRenderOptions = {}
) => {
  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <AllTheProviders swrConfig={swrConfig}>{children}</AllTheProviders>
  );

  return render(ui, { wrapper: Wrapper, ...options });
};

interface CustomRenderHookOptions<Props> extends RenderHookOptions<Props> {
  swrConfig?: SWRConfiguration;
}

/**
 * renderHook with the same providers as render, so each hook gets its own
 * SWR cache. A test's own wrapper renders inside the providers.
 */
function customRenderHook<Result, Props>(
  hook: (initialProps: Props) => Result,
  { swrConfig, wrapper: Inner, ...options }: CustomRenderHookOptions<Props> = {}
) {
  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <AllTheProviders swrConfig={swrConfig}>
      {Inner ? <Inner>{children}</Inner> : children}
    </AllTheProviders>
  );

  return renderHook(hook, { wrapper: Wrapper, ...options });
}

export * from "@testing-library/react";
export { userEvent };

export { customRender as render, customRenderHook as renderHook };

/** Loads the code highlighter for `language` inside act, so the update that
 *  colors a rendered block lands before the test ends. */
export async function waitForHighlightedCode(language: string): Promise<void> {
  const { loadCodeHighlighter } =
    await import("@/lib/codeHighlight/highlighter");
  await act(async () => {
    await loadCodeHighlighter(language);
  });
  await act(async () => {});
}

export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

/**
 * Override jsdom's document visibility (always "visible" by default) so tests
 * can exercise hidden-tab behavior. Dispatch a "visibilitychange" event after
 * calling to notify listeners. Reset to visible in afterEach.
 */
export function setDocumentVisibility(visible: boolean) {
  Object.defineProperty(document, "hidden", {
    configurable: true,
    get: () => !visible,
  });
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => (visible ? "visible" : "hidden"),
  });
}

/**
 * Setup userEvent with optimized configuration for testing.
 * All user interactions are automatically wrapped in act() to prevent warnings.
 * Use this helper instead of userEvent.setup() directly.
 *
 * @example
 * const user = setupUser();
 * await user.click(button);
 * await user.type(input, "text");
 */
export function setupUser(options = {}) {
  const baseUser = userEvent.setup({
    delay: null, // Instant typing - batches state updates better
    ...options,
  });

  // Wrap all user-event methods in act() to prevent act warnings. We add this here
  // to prevent all callsites from needing to import and wrap user events in act()
  return new Proxy(baseUser, {
    get(target, prop) {
      const value = target[prop as keyof typeof target];

      // Only wrap methods (functions), not properties
      if (typeof value === "function") {
        return async (...args: any[]) => {
          const { act } = await import("@testing-library/react");
          return act(async () => {
            return (value as Function).apply(target, args);
          });
        };
      }

      return value;
    },
  });
}

/** The English message at `path`. A missing key fails the test. */
export function copy(path: string): string {
  const raw = path
    .split(".")
    .reduce<unknown>(
      (node, key) =>
        node !== null && typeof node === "object"
          ? (node as Record<string, unknown>)[key]
          : undefined,
      englishMessages
    );
  expect({ key: path, type: typeof raw }).toEqual({
    key: path,
    type: "string",
  });
  return raw as string;
}

/** Expects each box from `element` up to the settings page's scroll container
 *  to take the free height of its column or all of its parent's, so a
 *  growing child (a `SplitCard` with `grow`) ends where the window does. */
export function expectFillsPage(element: Element | null): void {
  const scroller = document.getElementById("page-wrapper-scroll-container");
  const fills = (box: HTMLElement) =>
    ["flex-1", "h-full", "min-h-full"].some((name) =>
      box.classList.contains(name)
    ) || box.style.flexGrow === "1";
  expect(element).toBeInstanceOf(HTMLElement);
  const broken: string[] = [];
  let box = element instanceof HTMLElement ? element : null;
  while (box && box !== scroller) {
    if (!fills(box)) broken.push(box.outerHTML.slice(0, 120));
    box = box.parentElement;
  }
  expect(box).toBe(scroller);
  expect(broken).toEqual([]);
}

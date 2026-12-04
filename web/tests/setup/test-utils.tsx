import React, { ReactElement } from "react";
import { act, render, RenderOptions } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SWRConfig } from "swr";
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
  swrConfig?: Record<string, any>;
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
        // Serve app settings without a request. `useSettings` does not
        // revalidate cached data, so it never fetches them.
        fallback: {
          [SWR_KEYS.settings]: {
            ...DEFAULT_SETTINGS,
            ee_features_enabled: false,
          },
        },
        // Merge any custom SWR config passed from tests
        ...swrConfig,
      }}
    >
      {/* Tests always render the English catalog, matching the app default. */}
      <NextIntlClientProvider
        timeZone="UTC"
        locale="en"
        messages={englishMessages}
      >
        <TooltipPrimitive.Provider>{children}</TooltipPrimitive.Provider>
      </NextIntlClientProvider>
    </SWRConfig>
  );
}

interface CustomRenderOptions extends Omit<RenderOptions, "wrapper"> {
  swrConfig?: Record<string, any>;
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

// Re-export everything from @testing-library/react
export * from "@testing-library/react";
export { userEvent };

// Override render with our custom render
export { customRender as render };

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
    // Configure for React 18 to reduce act warnings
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

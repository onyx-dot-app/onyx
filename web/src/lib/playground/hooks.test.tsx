/**
 * @jest-environment jsdom
 */
import { renderHook } from "@testing-library/react";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { NextIntlClientProvider } from "next-intl";
import englishMessages from "@/i18n/messages/en.json";
import {
  usePlaygroundCapTooltips,
  usePlaygroundRestriction,
  usePlaygroundRestrictions,
} from "@/lib/playground/hooks";
import {
  PlaygroundRestrictedFeature,
  PlaygroundRestrictionReason,
} from "@/lib/playground/types";
import { useSettings } from "@/lib/settings/hooks";

import type { SalesHandoff } from "@/lib/playground-sales/types";
import {
  ASK_ADMIN_HANDOFF,
  NO_HANDOFF,
} from "@tests/setup/salesHandoffTestUtils";

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: jest.fn(),
}));

let mockHandoff: SalesHandoff = NO_HANDOFF;
jest.mock("@/lib/playground-sales/hooks", () => ({
  useSalesHandoff: () => mockHandoff,
}));

afterEach(() => {
  mockHandoff = NO_HANDOFF;
});

const mockUseSettings = useSettings as jest.MockedFunction<typeof useSettings>;

function stubRestrictions(
  restrictions: PlaygroundRestrictedFeature[] | undefined
) {
  mockUseSettings.mockReturnValue({
    playground_restrictions: restrictions,
  } as ReturnType<typeof useSettings>);
}

function wrapper({ children }: { children: React.ReactNode }) {
  return (
    <NextIntlClientProvider
      timeZone="UTC"
      locale="en"
      messages={englishMessages}
    >
      {children}
    </NextIntlClientProvider>
  );
}

test("is empty while the settings have not arrived", () => {
  stubRestrictions(undefined);
  const { result } = renderHook(() => usePlaygroundRestrictions(), { wrapper });
  expect(result.current.size).toBe(0);
});

test("holds what the server reports", () => {
  stubRestrictions([
    PlaygroundRestrictedFeature.SSO,
    PlaygroundRestrictedFeature.LLM_GATEWAY,
  ]);
  const { result } = renderHook(() => usePlaygroundRestrictions(), { wrapper });
  expect(result.current.has(PlaygroundRestrictedFeature.SSO)).toBe(true);
  expect(result.current.has(PlaygroundRestrictedFeature.SCIM)).toBe(false);
});

test("an Enterprise-only feature is restricted with the Enterprise reason", () => {
  stubRestrictions([PlaygroundRestrictedFeature.SSO]);
  const { result } = renderHook(
    () => usePlaygroundRestriction(PlaygroundRestrictedFeature.SSO),
    {
      wrapper,
    }
  );
  expect(result.current.restricted).toBe(true);
  expect(result.current.reason).toBe(PlaygroundRestrictionReason.ENTERPRISE);
  expect(result.current.title).toBe("Playground Limit");
  expect(toPlainString(result.current.description)).toContain(
    "Enterprise feature"
  );
  expect(result.current.tooltip).toContain("Not available on the playground");
});

test("a switched-off feature says it is off on the playground", () => {
  stubRestrictions([PlaygroundRestrictedFeature.SERVICE_ACCOUNT_KEYS]);
  const { result } = renderHook(
    () =>
      usePlaygroundRestriction(
        PlaygroundRestrictedFeature.SERVICE_ACCOUNT_KEYS
      ),
    { wrapper }
  );
  expect(result.current.restricted).toBe(true);
  expect(result.current.reason).toBe(PlaygroundRestrictionReason.SWITCHED_OFF);
  expect(toPlainString(result.current.description)).toContain("switched off");
});

test("the model pages say the playground runs on our keys", () => {
  stubRestrictions([PlaygroundRestrictedFeature.LLM_PROVIDERS]);
  const { result } = renderHook(
    () => usePlaygroundRestriction(PlaygroundRestrictedFeature.LLM_PROVIDERS),
    { wrapper }
  );
  expect(result.current.reason).toBe(PlaygroundRestrictionReason.OWN_KEYS);
  expect(toPlainString(result.current.description)).toContain(
    "our own model keys"
  );
});

test("a feature the server does not list is not restricted", () => {
  stubRestrictions([PlaygroundRestrictedFeature.SSO]);
  const { result } = renderHook(
    () => usePlaygroundRestriction(PlaygroundRestrictedFeature.SCIM),
    {
      wrapper,
    }
  );
  expect(result.current.restricted).toBe(false);
});

test("the answer is known once the core settings have arrived", () => {
  mockUseSettings.mockReturnValue({
    isLoading: true,
  } as ReturnType<typeof useSettings>);
  const loading = renderHook(
    () => usePlaygroundRestriction(PlaygroundRestrictedFeature.SSO),
    { wrapper }
  );
  expect(loading.result.current.known).toBe(false);
  expect(loading.result.current.restricted).toBe(false);

  mockUseSettings.mockReturnValue({
    isLoading: false,
    error: new Error("settings unavailable"),
  } as ReturnType<typeof useSettings>);
  const failed = renderHook(
    () => usePlaygroundRestriction(PlaygroundRestrictedFeature.SSO),
    { wrapper }
  );
  expect(failed.result.current.known).toBe(false);

  // A branding outage is not a core failure: the list arrived, so the
  // answer is known even though the settings hook reports an error.
  mockUseSettings.mockReturnValue({
    isLoading: false,
    error: new Error("branding unavailable"),
    playground_restrictions: [PlaygroundRestrictedFeature.SSO],
  } as ReturnType<typeof useSettings>);
  const branding = renderHook(
    () => usePlaygroundRestriction(PlaygroundRestrictedFeature.SSO),
    { wrapper }
  );
  expect(branding.result.current.known).toBe(true);
  expect(branding.result.current.restricted).toBe(true);

  stubRestrictions([]);
  const loaded = renderHook(
    () => usePlaygroundRestriction(PlaygroundRestrictedFeature.SSO),
    { wrapper }
  );
  expect(loaded.result.current.known).toBe(true);
});

test("a surface without a feature key is never restricted", () => {
  stubRestrictions([
    PlaygroundRestrictedFeature.SSO,
    PlaygroundRestrictedFeature.SCIM,
  ]);
  const { result } = renderHook(() => usePlaygroundRestriction(undefined), {
    wrapper,
  });
  expect(result.current.restricted).toBe(false);
  expect(result.current.reason).toBeUndefined();
});

test("a control disabled at a cap tells a member to contact their admin", () => {
  mockHandoff = ASK_ADMIN_HANDOFF;
  const { result } = renderHook(() => usePlaygroundCapTooltips(), { wrapper });
  expect(result.current.connectors).toBe(
    "The playground's connector limit is reached. Remove one to add another. Contact your admin."
  );
  expect(result.current.mcpServers).toMatch(
    /MCP servers.*Contact your admin\.$/
  );
  expect(result.current.customApis).toMatch(
    /custom APIs.*Contact your admin\.$/
  );
});

import { SeedContext } from "@/lib/dev/hooks";
import type { ReactNode } from "react";
import { act, renderHook, waitFor } from "@testing-library/react";
import { SWRConfig } from "swr";
import {
  useAgentChatIntegrations,
  useMemberIntegrations,
  useToolIntegration,
} from "@/lib/integrations/hooks";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

function wrapper({ children }: { children: ReactNode }) {
  return (
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      {children}
    </SWRConfig>
  );
}

const linear = makeMemberIntegration();
const reports = makeMemberIntegration({ id: 2, name: "Reports API" });

afterEach(() => jest.restoreAllMocks());

test("an agent's integrations come from the server list", async () => {
  mockFetch({
    "/api/integrations": [reports, linear],
    "/api/integrations/agents/8": [2, 1, 9],
  });
  const { result } = renderHook(() => useAgentChatIntegrations(8), {
    wrapper,
  });
  await waitFor(() => expect(result.current.integrations).toHaveLength(2));
  expect(result.current.integrationIds).toEqual([1, 2, 9]);
  expect(result.current.integrations.map((entry) => entry.name)).toEqual([
    "Linear",
    "Reports API",
  ]);
});

test("an agent's integration is connected when its sign-in works, whatever the user's choice", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
        access: makeAccess({
          reason: "turned_off",
          user_choice: false,
          user_enabled: false,
        }),
      }),
      makeMemberIntegration({
        id: 2,
        name: "Reports API",
        access: makeAccess({
          reason: "turned_off",
          user_choice: false,
          user_enabled: false,
        }),
      }),
    ],
    "/api/integrations/agents/8": [1, 2],
  });
  const { result } = renderHook(() => useAgentChatIntegrations(8), {
    wrapper,
  });
  await waitFor(() => expect(result.current.integrations).toHaveLength(2));
  expect(
    result.current.integrations.map(({ name, access }) => [
      name,
      access.state,
      access.reason,
    ])
  ).toEqual([
    ["Linear", "connected", null],
    ["Reports API", "not_connected", "never_connected"],
  ]);
});

test("a failed list read leaves the agent's integrations unknown", async () => {
  mockFetch({
    "/api/integrations": [linear, reports],
    "/api/integrations/agents/8": new Response(
      JSON.stringify({ detail: "down" }),
      {
        status: 500,
      }
    ),
  });
  const { result } = renderHook(() => useAgentChatIntegrations(8), {
    wrapper,
  });
  await waitFor(() => expect(result.current.error).toBeDefined());
  expect(result.current.integrationIds).toBeNull();
  expect(result.current.integrations).toEqual([]);
});

test("refresh reads the agent's integrations again", async () => {
  let agentIds = [1];
  mockFetch({
    "/api/integrations": [linear, reports],
    "/api/integrations/agents/8": () => agentIds,
  });
  const { result } = renderHook(() => useAgentChatIntegrations(8), {
    wrapper,
  });
  await waitFor(() => expect(result.current.integrations).toHaveLength(1));

  agentIds = [1, 2];
  await act(() => result.current.refresh());
  expect(result.current.integrations.map((entry) => entry.name)).toEqual([
    "Linear",
    "Reports API",
  ]);
});

test("a failed refresh leaves the agent's integrations unknown", async () => {
  let fail = false;
  mockFetch({
    "/api/integrations": [linear],
    "/api/integrations/agents/8": () =>
      fail ? new Response(null, { status: 500 }) : [1],
  });
  const { result } = renderHook(() => useAgentChatIntegrations(8), {
    wrapper,
  });
  await waitFor(() => expect(result.current.integrationIds).toEqual([1]));

  fail = true;
  await act(() => result.current.refresh());
  await waitFor(() => expect(result.current.integrationIds).toBeNull());
});

test("a tool call's integration comes from the call, then the tool list", async () => {
  mockFetch({
    "/api/integrations": [reports, linear],
    "/api/tool": [{ id: 5, integration_id: 2 }],
  });
  const { result } = renderHook(
    () => ({
      named: useToolIntegration(5, 1),
      listed: useToolIntegration(5, null),
      none: useToolIntegration(null, null),
    }),
    { wrapper }
  );
  await waitFor(() =>
    expect(result.current.listed.integration?.name).toBe("Reports API")
  );
  expect(result.current.named.integrationId).toBe(1);
  expect(result.current.none).toEqual({
    integrationId: null,
    integration: null,
  });
});

test("integration examples do not mask account errors in connection dialogs", async () => {
  mockFetch({ "/api/integrations": new Response(null, { status: 403 }) });
  const { result } = renderHook(() => useMemberIntegrations(), {
    wrapper: ({ children }) =>
      wrapper({
        children: (
          <SeedContext.Provider value={{ integrations: [reports] }}>
            {children}
          </SeedContext.Provider>
        ),
      }),
  });
  await waitFor(() => expect(result.current.error).toBeDefined());
  expect(result.current.data).toBeUndefined();
});

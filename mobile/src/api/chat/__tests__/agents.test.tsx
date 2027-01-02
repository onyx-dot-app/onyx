import { beforeEach, describe, expect, it, jest } from "@jest/globals";
import type { Mock } from "jest-mock";
import * as React from "react";
import { act, renderHook, waitFor } from "@testing-library/react-native";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { apiFetch, type ApiFetchInit } from "@/api/client";
import { useAgents } from "@/api/chat/agents";

jest.mock("@/api/client");
jest.mock("@/state/session", () => ({
  useSession: (selector: (s: { serverUrl: string | null }) => unknown) =>
    selector({ serverUrl: "https://example.test" }),
}));
jest.mock("@/hooks/useCurrentUser", () => ({
  useCurrentUser: () => ({ data: { is_anonymous_user: false } }),
}));

// generic `apiFetch<T>` makes jest.mocked() infer `never`; cast to a concrete Mock.
const apiFetchMock = apiFetch as unknown as Mock<
  (path: string, init?: ApiFetchInit) => Promise<unknown>
>;

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe("useAgents", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
  });

  it("is not ready for a new chat until the user's states load", async () => {
    let resolveStates: (states: unknown) => void = () => undefined;
    apiFetchMock.mockImplementation((path) =>
      path === "/persona/states"
        ? new Promise((resolve) => {
            resolveStates = resolve;
          })
        : Promise.resolve([
            { id: 1, name: "Off for me", installation_policy: "DEFAULT" },
            { id: 2, name: "On for me", installation_policy: "AVAILABLE" },
          ]),
    );

    const { result } = renderHook(() => useAgents(), { wrapper });

    await waitFor(() =>
      expect(apiFetchMock).toHaveBeenCalledWith("/persona", expect.anything()),
    );
    // A saved chat still finds its agent in the list.
    await waitFor(() => expect(result.current.agents).toHaveLength(2));
    expect(result.current.agentsReady).toBe(false);

    await act(async () => {
      resolveStates([
        { persona_id: 1, installation_policy: "DEFAULT", active: false },
        { persona_id: 2, installation_policy: "AVAILABLE", active: true },
      ]);
    });

    await waitFor(() => expect(result.current.agentsReady).toBe(true));
    expect(result.current.agents.map((a) => [a.id, a.active])).toEqual([
      [1, false],
      [2, true],
    ]);
  });
});

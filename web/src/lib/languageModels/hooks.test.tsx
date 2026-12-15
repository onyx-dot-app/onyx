/**
 * @jest-environment jsdom
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

import {
  useAdminLanguageModels,
  useCatalogModelCapabilities,
  useLanguageModels,
  useLlmDefaults,
} from "@/lib/languageModels/hooks";
import type { DefaultModel } from "@/lib/languageModels/types";

const mockUseSWR = jest.fn();

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/admin/configuration/llm",
  useSearchParams: () => new URLSearchParams(),
}));

jest.mock("swr", () => ({
  __esModule: true,
  default: (...args: unknown[]) => mockUseSWR(...args),
}));

interface ProviderFixture {
  id: number;
  name: string | null;
}

function mockProvidersResponse(
  providers: ProviderFixture[],
  defaultVision: DefaultModel | null,
  defaultChatNaming: DefaultModel | null = null,
  defaultSearchSelection: DefaultModel | null = null
): void {
  mockUseSWR.mockReturnValue({
    data: {
      providers: providers.map((p) => ({
        id: p.id,
        name: p.name,
        provider: "openai",
        provider_display_name: p.name ?? "OpenAI",
        model_configurations: [
          {
            id: p.id * 100,
            name: "gpt-6-sol",
            is_enabled: true,
            max_input_tokens: null,
            supports_image_input: true,
            supports_reasoning: false,
          },
        ],
      })),
      default_text: null,
      default_vision: defaultVision,
      default_search_selection: defaultSearchSelection,
      default_chat_naming: defaultChatNaming,
      default_memory_dreaming: null,
    },
    error: undefined,
    mutate: jest.fn(),
  });
}

describe("useLlmDefaults", () => {
  beforeEach(() => {
    mockUseSWR.mockReset();
  });

  it("resolves a default whose provider has no display name", () => {
    // `llm_provider.name` is nullable and well-known providers are routinely
    // saved without one. Requiring a name here dropped a configured default and
    // the admin pickers rendered it as unset.
    mockProvidersResponse([{ id: 7, name: null }], {
      provider_id: 7,
      model_name: "gpt-6-sol",
    });

    const { result } = renderHook(() => useLlmDefaults());

    expect(result.current.defaultVision).toEqual({
      providerId: 7,
      modelName: "gpt-6-sol",
    });
  });

  it("resolves a default whose provider has a display name", () => {
    mockProvidersResponse([{ id: 7, name: "Azure Prod" }], {
      provider_id: 7,
      model_name: "gpt-6-sol",
    });

    const { result } = renderHook(() => useLlmDefaults());

    expect(result.current.defaultVision?.providerId).toBe(7);
  });

  it("returns null when the stored provider is no longer in the list", () => {
    mockProvidersResponse([{ id: 7, name: "Azure Prod" }], {
      provider_id: 999,
      model_name: "gpt-6-sol",
    });

    const { result } = renderHook(() => useLlmDefaults());

    expect(result.current.defaultVision).toBeNull();
  });

  it("keys off provider id, not position, when display names collide", () => {
    mockProvidersResponse(
      [
        { id: 43, name: "Daily" },
        { id: 54, name: "Daily" },
      ],
      { provider_id: 54, model_name: "gpt-6-sol" }
    );

    const { result } = renderHook(() => useLlmDefaults());

    expect(result.current.defaultVision?.providerId).toBe(54);
  });
});

describe.each([
  ["useLanguageModels", useLanguageModels],
  ["useAdminLanguageModels", useAdminLanguageModels],
])("%s task model defaults", (_name, useModels) => {
  beforeEach(() => mockUseSWR.mockReset());
  afterEach(() => jest.restoreAllMocks());

  it("keeps page and search capability filters consistent with the listing", async () => {
    mockUseSWR.mockReturnValue({
      data: {
        providers: [
          {
            id: 7,
            provider: "openrouter",
            model_configurations: [],
            next_model_configuration_offset: 10,
          },
        ],
      },
      mutate: jest.fn(),
    });
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockImplementation(
        async () =>
          new Response(
            JSON.stringify({ model_configurations: [], next_offset: 20 }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
      );
    const { result } = renderHook(() => useModels());
    await act(async () => {
      await result.current.modelPaging.loadMore();
    });
    await act(async () => {
      await result.current.modelPaging.search("jev");
    });
    await act(async () => {
      await result.current.modelPaging.loadMoreSearch();
    });
    const scope = _name === "useLanguageModels" ? "&flow_type=chat" : "";
    expect(fetchSpy.mock.calls.map(([url]) => url)).toEqual([
      `/api/llm/provider/7/models?offset=10${scope}`,
      `/api/llm/provider/7/models?offset=0&query=jev${scope}`,
      `/api/llm/provider/7/models?offset=20&query=jev${scope}`,
    ]);
  });

  it("exposes naming and search defaults independently", () => {
    mockProvidersResponse(
      [
        { id: 7, name: null },
        { id: 8, name: "Search provider" },
      ],
      null,
      { provider_id: 7, model_name: "gpt-6-luna" },
      { provider_id: 8, model_name: "search-mini" }
    );
    const { result } = renderHook(() => useModels());
    expect(result.current.defaultChatNaming).toEqual({
      provider_id: 7,
      model_name: "gpt-6-luna",
    });
    expect(result.current.defaultSearchSelection).toEqual({
      provider_id: 8,
      model_name: "search-mini",
    });
    expect(result.current).not.toHaveProperty("defaultFast");
  });

  it("does not derive search selection from the naming default", () => {
    mockProvidersResponse([{ id: 7, name: null }], null, {
      provider_id: 7,
      model_name: "gpt-6-luna",
    });
    const { result } = renderHook(() => useModels());
    expect(result.current.defaultSearchSelection).toBeNull();
  });

  it("does not derive naming from the search default", () => {
    mockProvidersResponse([{ id: 8, name: "Search provider" }], null, null, {
      provider_id: 8,
      model_name: "search-mini",
    });
    const { result } = renderHook(() => useModels());
    expect(result.current.defaultChatNaming).toBeNull();
  });
});

describe("useCatalogModelCapabilities", () => {
  const actualSwr = jest.requireActual<typeof import("swr")>("swr");
  let fetchSpy: jest.SpyInstance;

  beforeEach(() => {
    mockUseSWR.mockReset();
    mockUseSWR.mockImplementation((...args: unknown[]) =>
      (actualSwr.default as (...a: unknown[]) => unknown)(...args)
    );
    fetchSpy = jest.spyOn(global, "fetch");
  });

  afterEach(() => {
    fetchSpy.mockRestore();
  });

  function wrapper({ children }: { children: ReactNode }) {
    return (
      <actualSwr.SWRConfig value={{ provider: () => new Map() }}>
        {children}
      </actualSwr.SWRConfig>
    );
  }

  it("does not keep the previous provider's answer while the new one loads", async () => {
    fetchSpy.mockImplementation((input: RequestInfo | URL) => {
      const params = new URL(String(input), "http://localhost").searchParams;
      if (params.get("provider_type") !== "anthropic") {
        // The answer for the new provider never arrives.
        return new Promise<Response>(() => {});
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => [
          {
            model_name: "shared-model",
            capabilities_from_catalog: true,
            supports_image_input: true,
          },
        ],
      } as Response);
    });

    const { result, rerender } = renderHook(
      ({ provider }) => useCatalogModelCapabilities(provider, ["shared-model"]),
      { wrapper, initialProps: { provider: "anthropic" } }
    );
    await waitFor(() => {
      expect(result.current.get("shared-model")?.supports_image_input).toBe(
        true
      );
    });

    rerender({ provider: "openai" });
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledTimes(2);
    });
    expect(result.current.get("shared-model")).toBeUndefined();
  });
});

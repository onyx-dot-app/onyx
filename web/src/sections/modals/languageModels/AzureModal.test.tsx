/**
 * Azure modal: the deployments listing and the image deployments it finds.
 */

import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import AzureModal from "@/sections/modals/languageModels/AzureModal";
import { LLMProviderView } from "@/lib/languageModels/types";

const mockMutate = jest.fn();
const mockCatalog: { loaded: boolean } = { loaded: true };
const mockImageProviders: { data: unknown[] | undefined } = {
  data: undefined,
};
jest.mock("swr", () => {
  const actual = jest.requireActual("swr");
  return {
    ...actual,
    useSWRConfig: () => ({ mutate: mockMutate }),
    __esModule: true,
    default: (key: string | null) => ({
      data:
        key === "/api/admin/image-generation/llm-providers"
          ? mockImageProviders.data
          : key === "/api/admin/image-generation/catalog/azure" &&
              mockCatalog.loaded
            ? [
                {
                  name: "gpt-image-1",
                  display_name: null,
                  is_recommended: false,
                  image_provider_id: null,
                },
              ]
            : undefined,
      error: undefined,
      isLoading: false,
    }),
  };
});

jest.mock("@opal/layouts/toast/store", () => {
  const toastFn = Object.assign(jest.fn(), {
    success: jest.fn(),
    error: jest.fn(),
    info: jest.fn(),
    warning: jest.fn(),
    dismiss: jest.fn(),
    clearAll: jest.fn(),
    _markLeaving: jest.fn(),
  });
  return {
    toast: toastFn,
    useToast: () => ({
      toast: toastFn,
      dismiss: toastFn.dismiss,
      clearAll: toastFn.clearAll,
    }),
  };
});

jest.mock("@/lib/tiers/hooks", () => ({
  useTierAtLeast: () => false,
}));

const SINGLE_DEPLOYMENT_MESSAGE =
  "This Target URI supports one chat model. To use several deployments, paste the resource endpoint.";

const NEEDS_CREDENTIALS_MESSAGE =
  "Enter the endpoint and API key to list your deployments, or add a deployment by name below.";

const provider = (overrides: Partial<LLMProviderView>): LLMProviderView => ({
  id: 3,
  name: "Azure",
  provider: "azure",
  api_key: "sk-****",
  api_base: "https://my-resource.services.ai.azure.com",
  api_version: "v1",
  custom_config: null,
  is_public: true,
  is_auto_mode: false,
  groups: [],
  personas: [],
  deployment_name: null,
  model_configurations: [
    {
      name: "gpt-6-luna",
      is_enabled: true,
      max_input_tokens: null,
      supports_image_input: true,
      supports_reasoning: false,
    },
  ],
  ...overrides,
});

describe("Azure deployments listing", () => {
  let fetchSpy: jest.SpyInstance;

  beforeEach(() => {
    jest.clearAllMocks();
    mockImageProviders.data = undefined;
    fetchSpy = jest.spyOn(global, "fetch");
  });

  afterEach(() => {
    fetchSpy.mockRestore();
  });

  test("a Target URI that names a deployment turns the listing off and says why", async () => {
    render(
      <AzureModal
        existingLlmProvider={provider({
          deployment_name: "gpt-6-luna",
          api_version: "2025-01-01-preview",
        })}
        onOpenChange={() => {}}
      />
    );

    expect(
      await screen.findByText(SINGLE_DEPLOYMENT_MESSAGE)
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Refresh models" })
    ).not.toBeInTheDocument();
  });

  test("a fixed deployment disables conflicting rows on save and offers no other chat models", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    fetchSpy.mockResolvedValue(
      new Response(JSON.stringify({ id: 3 }), { status: 200 })
    );
    const row = provider({}).model_configurations[0]!;
    render(
      <AzureModal
        existingLlmProvider={provider({
          deployment_name: "gpt-6-luna",
          model_configurations: [
            { ...row, is_enabled: false },
            { ...row, name: "gpt-5" },
            { ...row, name: "gpt-6-sol" },
          ],
        })}
        onOpenChange={() => {}}
      />
    );
    expect(await screen.findByText("gpt-6-luna")).toBeInTheDocument();
    expect(screen.queryByText("gpt-5")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Add Model" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Select All" })
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /update/i }));
    await waitFor(() => {
      const save = fetchSpy.mock.calls.find(
        ([, init]) => init?.method === "PUT"
      );
      expect(save).toBeDefined();
      const body = JSON.parse(save![1].body);
      expect(
        body.model_configurations.filter(
          (m: { is_enabled: boolean }) => m.is_enabled
        )
      ).toEqual([expect.objectContaining({ name: "gpt-6-luna" })]);
    });
  });

  test("switching a custom deployment to a resource restores discovery and manual entry", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    render(
      <AzureModal
        existingLlmProvider={provider({ deployment_name: "production" })}
        onOpenChange={() => {}}
      />
    );
    expect(await screen.findByText("gpt-6-luna")).toBeInTheDocument();
    const endpoint = screen.getByPlaceholderText(/your-resource/);
    await user.clear(endpoint);
    await user.paste("https://my-resource.services.ai.azure.com");
    expect(
      await screen.findByRole("button", { name: "Refresh models" })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Add Model" })
    ).toBeInTheDocument();
  });

  test("an empty list shows one line, no search, and Fetch models in the header", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    fetchSpy.mockResolvedValue(
      new Response(JSON.stringify([]), { status: 200 })
    );

    render(
      <AzureModal
        existingLlmProvider={provider({ model_configurations: [] })}
        onOpenChange={() => {}}
      />
    );

    expect(
      await screen.findByText(
        "No models yet. Fetch models or add one by name below."
      )
    ).toBeInTheDocument();
    expect(screen.queryByText("No models")).not.toBeInTheDocument();
    expect(
      screen.queryByPlaceholderText("Search models")
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Refresh models" })
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Fetch models" }));

    await waitFor(() =>
      expect(String(fetchSpy.mock.calls[0]?.[0])).toContain(
        "/api/admin/llm/azure/available-models"
      )
    );
  });

  test("a resource endpoint lists deployments, and a connected image deployment saves its base model", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    fetchSpy.mockImplementation(async (url: RequestInfo | URL) => {
      if (String(url).includes("/azure/available-models")) {
        return new Response(
          JSON.stringify([
            {
              name: "gpt-6-luna",
              display_name: "gpt-6-luna",
              max_input_tokens: null,
              supports_image_input: true,
              supports_reasoning: false,
              base_model: "gpt-6-luna",
              supports_image_generation: false,
            },
            {
              name: "team-images",
              display_name: "team-images",
              max_input_tokens: null,
              supports_image_input: false,
              supports_reasoning: false,
              base_model: "gpt-image-1",
              supports_image_generation: true,
            },
          ]),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({ id: 3 }), { status: 200 });
    });

    render(
      <AzureModal existingLlmProvider={provider({})} onOpenChange={() => {}} />
    );

    expect(
      screen.queryByText(SINGLE_DEPLOYMENT_MESSAGE)
    ).not.toBeInTheDocument();
    // With models listed, the header offers a labeled Refresh models button,
    // the search shows, and the rows scroll in a capped area.
    expect(screen.getByPlaceholderText("Search models")).toBeInTheDocument();
    expect(screen.getByTestId("models-card-rows")).toHaveClass("max-h-[20rem]");
    expect(
      screen.queryByRole("button", { name: "Fetch models" })
    ).not.toBeInTheDocument();
    await user.click(await screen.findByText("Refresh models"));
    await waitFor(() =>
      expect(String(fetchSpy.mock.calls[0]?.[0])).toContain("available-models")
    );
    // The image row names the model behind its deployment, as chat rows do.
    expect(await screen.findByText("gpt-image-1")).toBeInTheDocument();
    const imageRow = (await screen.findByText("team-images")).closest(
      '[role="button"]'
    );
    expect(imageRow).not.toBeNull();
    await user.click(imageRow as HTMLElement);
    await user.click(screen.getByRole("button", { name: /update/i }));

    await waitFor(() => {
      const save = fetchSpy.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === "PUT"
      );
      expect(save).toBeDefined();
      const body = JSON.parse(String((save![1] as RequestInit).body));
      expect(body.image_models).toEqual([
        { name: "team-images", is_enabled: true, base_model: "gpt-image-1" },
      ]);
    });
  });

  test("a save after a fetch from a new resource stores the model behind each saved image deployment", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    mockImageProviders.data = [
      {
        llm_provider_id: 3,
        models: [
          {
            name: "team-images",
            display_name: null,
            base_model: "dall-e-3",
            is_recommended: false,
            model_configuration_id: 7,
            is_enabled: true,
            supports_image_generation: true,
          },
        ],
      },
    ];
    fetchSpy.mockImplementation(async (url: RequestInfo | URL) => {
      if (String(url).includes("/azure/available-models")) {
        return new Response(
          JSON.stringify([
            {
              name: "team-images",
              display_name: "team-images",
              max_input_tokens: null,
              supports_image_input: false,
              supports_reasoning: false,
              base_model: "gpt-image-1",
              supports_image_generation: true,
            },
          ]),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({ id: 3 }), { status: 200 });
    });

    render(
      <AzureModal existingLlmProvider={provider({})} onOpenChange={() => {}} />
    );

    const endpoint = screen.getByPlaceholderText(/your-resource/);
    await user.clear(endpoint);
    await user.type(endpoint, "https://other-resource.services.ai.azure.com");
    await user.click(await screen.findByText("Refresh models"));
    await waitFor(() =>
      expect(String(fetchSpy.mock.calls[0]?.[0])).toContain("available-models")
    );
    await screen.findByText("gpt-image-1");
    await user.click(screen.getByRole("button", { name: /update/i }));

    await waitFor(() => {
      const save = fetchSpy.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === "PUT"
      );
      expect(save).toBeDefined();
      const body = JSON.parse(String((save![1] as RequestInit).body));
      expect(body.api_base).toBe(
        "https://other-resource.services.ai.azure.com"
      );
      expect(body.image_models).toEqual([
        { name: "team-images", is_enabled: true, base_model: "gpt-image-1" },
      ]);
    });
  });

  test("a resource with only image deployments can save one", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    fetchSpy.mockImplementation(async (url: RequestInfo | URL) => {
      if (String(url).includes("/azure/available-models")) {
        return new Response(
          JSON.stringify([
            {
              name: "team-images",
              display_name: "team-images",
              max_input_tokens: null,
              supports_image_input: false,
              supports_reasoning: false,
              base_model: "gpt-image-1",
              supports_image_generation: true,
            },
          ]),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({ id: 3 }), { status: 200 });
    });

    render(
      <AzureModal
        existingLlmProvider={provider({ model_configurations: [] })}
        onOpenChange={() => {}}
      />
    );

    await user.click(
      await screen.findByRole("button", { name: "Fetch models" })
    );
    const imageRow = (await screen.findByText("team-images")).closest(
      '[role="button"]'
    );
    expect(imageRow).not.toBeNull();
    await user.click(imageRow as HTMLElement);

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /update/i })).toBeEnabled()
    );
  });

  test("an empty model list says what lists the deployments", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    render(<AzureModal onOpenChange={() => {}} />);

    expect(
      await screen.findByText(NEEDS_CREDENTIALS_MESSAGE)
    ).toBeInTheDocument();
    expect(screen.queryByText("No models")).not.toBeInTheDocument();

    await user.type(
      screen.getByPlaceholderText(/your-resource/),
      "https://my-resource.services.ai.azure.com"
    );
    await user.type(screen.getByLabelText(/api key/i), "key");

    expect(
      await screen.findByRole("button", { name: "Fetch models" })
    ).toBeInTheDocument();
    expect(
      screen.queryByText(NEEDS_CREDENTIALS_MESSAGE)
    ).not.toBeInTheDocument();
  });

  test("Add Model works without the image catalog, adding a chat model", async () => {
    mockCatalog.loaded = false;
    try {
      const user = setupUser({
        pointerEventsCheck: PointerEventsCheckLevel.Never,
      });
      fetchSpy.mockResolvedValue(
        new Response(JSON.stringify({ id: 3 }), { status: 200 })
      );
      render(
        <AzureModal
          existingLlmProvider={provider({})}
          onOpenChange={() => {}}
        />
      );

      const nameInput = await screen.findByPlaceholderText("Enter model name");
      await user.type(nameInput, "gpt-image-1");
      await user.click(screen.getByRole("button", { name: "Add Model" }));
      await user.click(screen.getByRole("button", { name: /update/i }));

      await waitFor(() => {
        const save = fetchSpy.mock.calls.find(
          ([, init]) => (init as RequestInit | undefined)?.method === "PUT"
        );
        expect(save).toBeDefined();
        const body = JSON.parse(String((save![1] as RequestInit).body));
        expect(
          body.model_configurations.map((m: { name: string }) => m.name)
        ).toContain("gpt-image-1");
        expect(body.image_models ?? []).toEqual([]);
      });
    } finally {
      mockCatalog.loaded = true;
    }
  });

  test("a typed image model becomes an image row and saves connected with its base model", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    fetchSpy.mockResolvedValue(
      new Response(JSON.stringify({ id: 3 }), { status: 200 })
    );

    render(
      <AzureModal
        existingLlmProvider={provider({ model_configurations: [] })}
        onOpenChange={() => {}}
      />
    );

    const nameInput = await screen.findByPlaceholderText("Enter model name");
    await user.type(nameInput, "gpt-image-1");
    await user.click(screen.getByRole("button", { name: "Add Model" }));
    await user.type(nameInput, "gpt-6-luna");
    await user.click(screen.getByRole("button", { name: "Add Model" }));

    const imageRow = (await screen.findByText("gpt-image-1")).closest(
      '[role="button"]'
    );
    expect(imageRow).not.toBeNull();
    await user.click(imageRow as HTMLElement);
    await user.click(screen.getByRole("button", { name: /update/i }));

    await waitFor(() => {
      const save = fetchSpy.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === "PUT"
      );
      expect(save).toBeDefined();
      const body = JSON.parse(String((save![1] as RequestInit).body));
      expect(body.image_models).toEqual([
        { name: "gpt-image-1", is_enabled: true, base_model: null },
      ]);
      const names = body.model_configurations.map(
        (m: { name: string }) => m.name
      );
      expect(names).toContain("gpt-6-luna");
      expect(names).not.toContain("gpt-image-1");
    });
  });

  test("the Image Deployment option shows only for a Target URI that names a deployment", async () => {
    const { unmount } = render(
      <AzureModal
        existingLlmProvider={provider({
          deployment_name: "gpt-image-1",
          api_version: "2025-01-01-preview",
        })}
        onOpenChange={() => {}}
      />
    );
    expect(await screen.findByText("Image Deployment")).toBeInTheDocument();
    unmount();

    render(
      <AzureModal existingLlmProvider={provider({})} onOpenChange={() => {}} />
    );
    expect(await screen.findByText("Models")).toBeInTheDocument();
    expect(screen.queryByText("Image Deployment")).not.toBeInTheDocument();
  });

  test("a single deployment supplies its own model", async () => {
    render(
      <AzureModal
        existingLlmProvider={provider({
          deployment_name: "gpt-6-luna",
          api_version: "2025-01-01-preview",
          model_configurations: [],
        })}
        onOpenChange={() => {}}
      />
    );

    expect(await screen.findByText("gpt-6-luna")).toBeInTheDocument();
    expect(
      screen.queryByText(NEEDS_CREDENTIALS_MESSAGE)
    ).not.toBeInTheDocument();
  });
});

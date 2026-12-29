/**
 * Integration Test: Custom LLM Provider Configuration Workflow
 *
 * Tests the complete user journey for configuring a custom LLM provider.
 * This tests the full workflow: open modal → form fill → test config → save → set as default
 */

import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import CustomModal from "@/sections/modals/languageModels/CustomModal";
import { toast } from "@opal/layouts";
import { SWR_KEYS } from "@/lib/swr-keys";

const mockMutate = jest.fn();
const MOCK_CUSTOM_PROVIDER_OPTIONS = [
  { value: "anthropic", label: "Anthropic" },
  { value: "cloudflare", label: "Cloudflare" },
  { value: "openai", label: "OpenAI" },
  { value: "typesafe", label: "TypeSafe" },
];
// The catalog knows claude-sonnet-4-6 under anthropic, with image input.
function mockCatalogCapabilities(key: string) {
  const params = new URL(key, "http://localhost").searchParams;
  const providerType = params.get("provider_type");
  return {
    providerType,
    entries: params.getAll("model_names").map((name) => {
      const known =
        providerType === "anthropic" && name === "claude-sonnet-4-6";
      return {
        model_name: name,
        capabilities_from_catalog: known,
        supports_image_input: known ? true : null,
      };
    }),
  };
}
jest.mock("swr", () => {
  const actual = jest.requireActual("swr");
  return {
    ...actual,
    useSWRConfig: () => ({ mutate: mockMutate }),
    __esModule: true,
    default: (key: string | null) => ({
      data:
        key === SWR_KEYS.customProviderNames
          ? MOCK_CUSTOM_PROVIDER_OPTIONS
          : key?.startsWith("/api/admin/llm/catalog-capabilities?")
            ? mockCatalogCapabilities(key)
            : undefined,
      error: undefined,
      isLoading: false,
    }),
  };
});

jest.mock("@opal/layouts/toast/store", () => {
  const success = jest.fn();
  const error = jest.fn();
  const toastFn = Object.assign(jest.fn(), {
    success,
    error,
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

// Mock useTierAtLeast — return false so the test exercises the
// non-paid-tier code path, matching the prior usePaidEnterpriseFeaturesEnabled
// mock behavior.
jest.mock("@/lib/tiers/hooks", () => ({
  useTierAtLeast: () => false,
}));

describe("Custom LLM Provider Configuration Workflow", () => {
  let fetchSpy: jest.SpyInstance;

  beforeEach(() => {
    jest.clearAllMocks();
    fetchSpy = jest.spyOn(global, "fetch");
  });

  afterEach(() => {
    fetchSpy.mockRestore();
  });

  async function fillBasicFields(
    user: ReturnType<typeof setupUser>,
    options: {
      name: string;
      provider: string;
      modelName: string;
    }
  ) {
    const nameInput = screen.getByPlaceholderText("Display Name");
    await user.type(nameInput, options.name);

    const providerInput = screen.getByPlaceholderText(
      "Provider ID string as shown on LiteLLM"
    );
    await user.click(providerInput);
    const providerOption = await screen.findByRole("option", {
      name: new RegExp(options.provider, "i"),
    });
    await user.click(providerOption);

    // Fill in model name (first model row)
    const modelNameInput = screen.getByPlaceholderText("Model name");
    await user.type(modelNameInput, options.modelName);
  }

  test("creates a new custom LLM provider successfully", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({}),
    } as Response);

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        id: 1,
        name: "My Custom Provider",
        provider: "openai",
      }),
    } as Response);

    render(<CustomModal onOpenChange={() => {}} />);

    await fillBasicFields(user, {
      name: "My Custom Provider",
      provider: "openai",
      modelName: "gpt-6.2-sol",
    });

    const submitButton = screen.getByRole("button", { name: /connect/i });
    await user.click(submitButton);

    // Verify test API was called first
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/admin/llm/test",
        expect.objectContaining({
          method: "POST",
          headers: { "Content-Type": "application/json" },
        })
      );
    });

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/admin/llm/provider?is_creation=true",
        expect.objectContaining({
          method: "PUT",
          headers: { "Content-Type": "application/json" },
        })
      );
    });

    // Custom providers must never be created in auto mode — auto mode would
    // merge the recommended models for matching providers (e.g. "openai").
    const createCall = fetchSpy.mock.calls.find(
      ([url]) => url === "/api/admin/llm/provider?is_creation=true"
    );
    expect(JSON.parse(createCall![1].body as string).is_auto_mode).toBe(false);

    // Verify SWR cache was invalidated
    expect(mockMutate).toHaveBeenCalledWith(
      "/api/admin/llm/provider?page_models=true"
    );
    expect(mockMutate).toHaveBeenCalledWith("/api/llm/provider");

    const personaProvidersMutateCall = mockMutate.mock.calls.find(
      ([key]) => typeof key === "function"
    );
    expect(personaProvidersMutateCall).toBeDefined();

    const personaProviderFilter = personaProvidersMutateCall?.[0] as (
      key: unknown
    ) => boolean;
    expect(personaProviderFilter("/api/llm/persona/42/providers")).toBe(true);
    expect(personaProviderFilter("/api/llm/provider")).toBe(false);
  });

  test("shows error when test configuration fails", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    fetchSpy.mockResolvedValueOnce({
      ok: false,
      status: 400,
      json: async () => ({ detail: "Invalid API key" }),
    } as Response);

    render(<CustomModal onOpenChange={() => {}} />);

    await fillBasicFields(user, {
      name: "Bad Provider",
      provider: "openai",
      modelName: "gpt-6.2-sol",
    });

    const submitButton = screen.getByRole("button", { name: /connect/i });
    await user.click(submitButton);

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/admin/llm/test",
        expect.objectContaining({
          method: "POST",
        })
      );
    });

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Invalid API key");
    });

    expect(
      fetchSpy.mock.calls.find((call) =>
        call[0].includes("/api/admin/llm/provider")
      )
    ).toBeUndefined();
  });

  test("updates an existing LLM provider without re-testing credentials when api key is unchanged", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    const existingProvider = {
      id: 1,
      name: "Existing Provider",
      provider: "anthropic",
      api_key: "old-key",
      api_base: "",
      api_version: "",
      model_configurations: [
        {
          name: "claude-opus-4-8",
          display_name: "",
          is_enabled: true,
          max_input_tokens: null,
          supports_image_input: false,
          supports_reasoning: false,
        },
      ],
      custom_config: {},
      is_public: true,
      // Simulates a provider saved before custom providers were excluded from
      // auto mode; the next update must flip it back to false.
      is_auto_mode: true,
      groups: [],
      personas: [],
      deployment_name: null,
    };

    // Only one mock needed — credential test is skipped when api_key is unchanged
    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({ ...existingProvider }),
    } as Response);

    render(
      <CustomModal
        existingLlmProvider={existingProvider}
        onOpenChange={() => {}}
      />
    );

    // Make a change to dirty the form (Update is disabled until dirty)
    const modelInputs = screen.getAllByPlaceholderText("Model name");
    await user.type(modelInputs[0]!, "-updated");

    const submitButton = screen.getByRole("button", { name: /update/i });
    await user.click(submitButton);

    // Verify update API was called (without is_creation param)
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/admin/llm/provider",
        expect.objectContaining({
          method: "PUT",
        })
      );
    });

    // The update must force auto mode off, repairing the stored provider.
    const updateCall = fetchSpy.mock.calls.find(
      ([url]) => url === "/api/admin/llm/provider"
    );
    expect(JSON.parse(updateCall![1].body as string).is_auto_mode).toBe(false);

    // Credential test should NOT have been called when only model name changed
    expect(fetchSpy).not.toHaveBeenCalledWith(
      "/api/admin/llm/test",
      expect.any(Object)
    );
  });

  test("preserves additional models when updating a provider", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    const existingProvider = {
      id: 7,
      name: "ArcAI",
      provider: "openai",
      api_key: "old-key",
      api_base: "https://example-openai-compatible.local/v1",
      api_version: "",
      model_configurations: [
        {
          name: "gpt-oss-20b-bw-failover",
          display_name: "",
          is_enabled: true,
          max_input_tokens: null,
          supports_image_input: false,
          supports_reasoning: false,
        },
      ],
      custom_config: {},
      is_public: true,
      is_auto_mode: false,
      groups: [],
      personas: [],
      deployment_name: null,
    };

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({}),
    } as Response);

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        ...existingProvider,
        model_configurations: [
          ...existingProvider.model_configurations,
          {
            name: "nemotron",
            display_name: "",
            is_enabled: true,
            max_input_tokens: null,
            supports_image_input: false,
            supports_reasoning: false,
          },
        ],
      }),
    } as Response);

    render(
      <CustomModal
        existingLlmProvider={existingProvider}
        onOpenChange={() => {}}
      />
    );

    await user.type(
      screen.getByPlaceholderText("Enter model name"),
      "nemotron"
    );
    await user.click(screen.getByRole("button", { name: /add model/i }));
    expect(screen.getAllByPlaceholderText("Model name")).toHaveLength(2);

    const submitButton = screen.getByRole("button", { name: /update/i });
    await user.click(submitButton);

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/admin/llm/provider",
        expect.objectContaining({
          method: "PUT",
        })
      );
    });

    const updateCall = fetchSpy.mock.calls.find(
      (call) =>
        call[0] === "/api/admin/llm/provider" &&
        call[1]?.method?.toUpperCase() === "PUT"
    );
    expect(updateCall).toBeDefined();

    const requestBody = JSON.parse(updateCall![1].body as string);
    expect(requestBody.model_configurations).toHaveLength(2);
    expect(requestBody.model_configurations).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ name: "gpt-oss-20b-bw-failover" }),
        expect.objectContaining({ name: "nemotron" }),
      ])
    );
  });

  test("shows the catalog's input type for a known model and locks it", async () => {
    const model = {
      display_name: "",
      is_enabled: true,
      max_input_tokens: null,
      // Saved values the catalog overrules for the known model.
      supports_image_input: false,
      supports_reasoning: false,
    };
    render(
      <CustomModal
        existingLlmProvider={{
          id: 3,
          name: "Claude",
          provider: "anthropic",
          api_key: "key",
          api_base: "",
          api_version: "",
          model_configurations: [
            { ...model, name: "claude-sonnet-4-6" },
            { ...model, name: "my-private-finetune" },
          ],
          custom_config: {},
          is_public: true,
          is_auto_mode: false,
          groups: [],
          personas: [],
          deployment_name: null,
        }}
        onOpenChange={() => {}}
      />
    );

    await waitFor(() => {
      const [known, unknown] = screen.getAllByRole("combobox", {
        name: "Input type",
      });
      expect(known).toBeDisabled();
      expect(known).toHaveValue("Text & Image");
      expect(unknown).toBeEnabled();
      expect(unknown).toHaveValue("Text Only");
    });
  });

  test("sets provider as default when shouldMarkAsDefault is true", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({}),
    } as Response);

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        id: 5,
        name: "New Default Provider",
        provider: "openai",
        model_configurations: [{ name: "gpt-6.2-sol", supports_chat: true }],
      }),
    } as Response);

    render(<CustomModal shouldMarkAsDefault={true} onOpenChange={() => {}} />);

    await fillBasicFields(user, {
      name: "New Default Provider",
      provider: "openai",
      modelName: "gpt-6.2-sol",
    });

    const submitButton = screen.getByRole("button", { name: /connect/i });
    await user.click(submitButton);

    await waitFor(() => {
      const saveCall = fetchSpy.mock.calls.find(([url]) =>
        String(url).startsWith("/api/admin/llm/provider")
      );
      expect(saveCall).toBeDefined();
      const body = JSON.parse(saveCall![1].body);
      expect(body.chat_default_candidate).toBe("gpt-6.2-sol");
    });
    expect(
      fetchSpy.mock.calls.some(([url]) => url === "/api/admin/llm/default")
    ).toBe(false);
  });

  test("never makes a decision-only provider the chat default", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });
    fetchSpy.mockResolvedValueOnce(new Response("{}"));
    fetchSpy.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          id: 5,
          name: "Decisions",
          provider: "typesafe",
          model_configurations: [
            {
              name: "system-one",
              supports_chat: false,
              supports_decisions: true,
            },
          ],
        })
      )
    );
    const onSuccess = jest.fn();
    render(
      <CustomModal
        shouldMarkAsDefault={true}
        onOpenChange={() => {}}
        onSuccess={onSuccess}
      />
    );
    await fillBasicFields(user, {
      name: "Decisions",
      provider: "typesafe",
      modelName: "system-one",
    });
    await user.click(screen.getByRole("button", { name: /connect/i }));
    await waitFor(() => expect(onSuccess).toHaveBeenCalled());
    expect(
      fetchSpy.mock.calls.some(([url]) => url === "/api/admin/llm/default")
    ).toBe(false);
  });

  test("shows error when provider creation fails", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({}),
    } as Response);

    fetchSpy.mockResolvedValueOnce({
      ok: false,
      status: 500,
      json: async () => ({ detail: "Database error" }),
    } as Response);

    render(<CustomModal onOpenChange={() => {}} />);

    await fillBasicFields(user, {
      name: "Test Provider",
      provider: "openai",
      modelName: "gpt-6.2-sol",
    });

    const submitButton = screen.getByRole("button", { name: /connect/i });
    await user.click(submitButton);

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith(
        "Failed to enable provider: Database error"
      );
    });
  });

  test("adds custom configuration key-value pairs", async () => {
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({}),
    } as Response);

    fetchSpy.mockResolvedValueOnce({
      ok: true,
      json: async () => ({ id: 1, name: "Provider with Custom Config" }),
    } as Response);

    render(<CustomModal onOpenChange={() => {}} />);

    const nameInput = screen.getByPlaceholderText("Display Name");
    await user.type(nameInput, "Cloudflare Provider");

    const providerInput = screen.getByPlaceholderText(
      "Provider ID string as shown on LiteLLM"
    );
    await user.click(providerInput);
    const providerOption = await screen.findByRole("option", {
      name: /cloudflare/i,
    });
    await user.click(providerOption);

    const addLineButton = screen.getByRole("button", {
      name: /add key and value pair/i,
    });
    await user.click(addLineButton);

    const keyInputs = screen.getAllByRole("textbox", {
      name: /e\.g\. OPENAI_ORGANIZATION \d+/,
    });
    const valueInputs = screen.getAllByRole("textbox", { name: /Value \d+/ });

    await user.type(keyInputs[0]!, "CLOUDFLARE_ACCOUNT_ID");
    await user.type(valueInputs[0]!, "my-account-id-123");

    const modelNameInput = screen.getByPlaceholderText("Model name");
    await user.type(modelNameInput, "@cf/meta/llama-2-7b-chat-int8");

    const submitButton = screen.getByRole("button", { name: /connect/i });
    await user.click(submitButton);

    await waitFor(() => {
      const createCall = fetchSpy.mock.calls.find((call) =>
        call[0].includes("/api/admin/llm/provider")
      );
      expect(createCall).toBeDefined();

      const requestBody = JSON.parse(createCall![1].body);
      expect(requestBody.custom_config).toEqual({
        CLOUDFLARE_ACCOUNT_ID: "my-account-id-123",
      });
    });
  });
});

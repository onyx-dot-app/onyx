import {
  makeProvider,
  render,
  screen,
  setupUser,
} from "@tests/setup/test-utils";
import AIProvidersPage from "@/views/admin/AIProvidersPage";
import type {
  LLMProviderFormProps,
  LLMProviderView,
} from "@/lib/languageModels/types";
import { SWR_KEYS } from "@/lib/swr-keys";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ back: jest.fn() }),
  usePathname: () => "/admin/ai-providers",
}));

jest.mock("@/lib/adminNavLabels", () => ({
  useAdminRouteTitle: () => () => "AI Providers",
}));

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({
    appName: "Onyx",
    hide_provider_grouping: false,
    model_routing_enabled: false,
  }),
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ isAdmin: false }),
}));

jest.mock("@/lib/analytics/hooks", () => ({
  PHFeatureFlag: { LANGUAGE_MODEL_CONFIGURATION_DISABLED: "disabled" },
  usePHFeatureFlag: () => false,
}));

const providers: LLMProviderView[] = [
  {
    id: 7,
    name: null,
    provider: "openai",
    api_key: null,
    api_base: null,
    api_version: null,
    custom_config: null,
    is_public: true,
    is_auto_mode: false,
    groups: [],
    personas: [],
    deployment_name: null,
    model_configurations: [
      {
        id: 11,
        name: "gpt-6-sol",
        display_name: "GPT-6 Sol",
        is_enabled: true,
        max_input_tokens: null,
        supports_image_input: true,
        supports_reasoning: false,
      },
      {
        id: 12,
        name: "gpt-6-luna",
        display_name: "GPT-6 Luna",
        is_enabled: false,
        max_input_tokens: null,
        supports_image_input: false,
        supports_reasoning: false,
      },
    ],
  },
];

jest.mock("@/sections/modals/languageModels/OpenAIModal", () => ({
  __esModule: true,
  default: ({ shouldMarkAsDefault }: LLMProviderFormProps) => (
    <div
      data-testid="chat-provider-setup"
      data-default={String(shouldMarkAsDefault)}
    />
  ),
}));

jest.mock("@/sections/modals/languageModels/AzureModal", () => ({
  __esModule: true,
  default: ({ existingLlmProvider }: LLMProviderFormProps) => (
    <div data-testid="azure-edit">
      {existingLlmProvider?.model_configurations.length}
    </div>
  ),
}));

let currentProviders = providers;

const typesafeProvider: LLMProviderView = {
  ...makeProvider({ id: 22, provider: "typesafe", model_configurations: [] }),
  purpose: "decision",
  api_key: null,
  api_base: null,
  api_version: null,
  custom_config: null,
  is_public: true,
  is_auto_mode: false,
  groups: [],
  personas: [],
  deployment_name: null,
};

providers.push({
  id: 8,
  name: "Search provider",
  provider: "openai",
  api_key: null,
  api_base: null,
  api_version: null,
  custom_config: null,
  is_public: true,
  is_auto_mode: false,
  groups: [],
  personas: [],
  deployment_name: null,
  model_configurations: [
    {
      id: 21,
      name: "search-mini",
      display_name: "Search Mini",
      is_enabled: false,
      max_input_tokens: null,
      supports_image_input: false,
      supports_reasoning: false,
    },
  ],
});

describe("AIProvidersPage", () => {
  beforeEach(() => {
    currentProviders = providers;
    jest.spyOn(global, "fetch").mockImplementation(async (input) => {
      if (input === SWR_KEYS.adminLlmProvidersPaged) {
        return new Response(
          JSON.stringify({
            providers: currentProviders,
            default_text: { provider_id: 7, model_name: "gpt-6-sol" },
            default_vision: null,
            default_chat_naming: { provider_id: 7, model_name: "gpt-6-luna" },
            default_search_selection: {
              provider_id: 8,
              model_name: "search-mini",
            },
          }),
          { headers: { "Content-Type": "application/json" } }
        );
      }
      if (input === SWR_KEYS.adminLlmProvider(7)) {
        return new Response(
          JSON.stringify({
            ...currentProviders[0],
            model_configurations: providers[0]?.model_configurations,
          })
        );
      }
      if (input === SWR_KEYS.llmRouterModels) return new Response("[]");
      if (input === SWR_KEYS.adminLlmProvidersWithImageModels) {
        return new Response(JSON.stringify({ providers: currentProviders }));
      }
      throw new Error(`Unexpected request: ${String(input)}`);
    });
  });
  afterEach(() => jest.restoreAllMocks());

  test("editing a fixed Azure provider loads the hidden models even when the picker fits on one page", async () => {
    const provider = providers[0];
    if (!provider) throw new Error("Missing provider fixture");
    currentProviders = [
      {
        ...provider,
        name: "Production",
        provider: "azure",
        deployment_name: "production",
        model_configurations: provider.model_configurations.slice(0, 1),
        next_model_configuration_offset: null,
      },
    ];
    const user = setupUser();
    render(<AIProvidersPage />);
    await user.click(
      await screen.findByRole("button", { name: "Edit Production" })
    );
    expect(await screen.findByTestId("azure-edit")).toHaveTextContent("2");
  });

  test("the chat default's provider has the tag of each role left on Chat Default", async () => {
    render(<AIProvidersPage />);
    // Memory is unset, so it runs on the chat default (provider 7).
    expect(await screen.findByText("Default Memory")).toBeInTheDocument();
    // A role with its own model has one tag, on that model's provider.
    expect(screen.getAllByText("Default Chat Naming")).toHaveLength(1);
    expect(screen.getAllByText("Default Search Decision")).toHaveLength(1);
  });

  test("TypeSafe does not prevent the first chat provider becoming default", async () => {
    currentProviders = [typesafeProvider];
    const user = setupUser();
    render(<AIProvidersPage />);
    // OpenAI has one card, for all of its models.
    await user.click(await screen.findByLabelText("Add OpenAI GPT"));
    expect(screen.getByTestId("chat-provider-setup")).toHaveAttribute(
      "data-default",
      "true"
    );
  });

  test("TypeSafe does not prevent deleting the last chat provider", async () => {
    const chatProvider = providers[0];
    if (!chatProvider) throw new Error("Missing chat provider fixture");
    currentProviders = [chatProvider, typesafeProvider];
    const user = setupUser();
    render(<AIProvidersPage />);
    await user.click(await screen.findByRole("button", { name: "Delete GPT" }));
    expect(screen.getByRole("button", { name: "Delete" })).toBeEnabled();
    expect(
      screen.getByText("Connect another provider to continue using chats.")
    ).toBeInTheDocument();
  });
});

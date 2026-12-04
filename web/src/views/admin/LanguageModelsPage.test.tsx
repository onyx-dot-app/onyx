import { render, screen, setupUser } from "@tests/setup/test-utils";
import LanguageModelsPage from "@/views/admin/LanguageModelsPage";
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
  usePathname: () => "/admin/default-models",
}));

jest.mock("@/lib/adminNavLabels", () => ({
  useAdminRouteTitle: () => () => "Language Models",
}));

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({
    appName: "Onyx",
    hide_provider_grouping: false,
    model_routing_enabled: false,
  }),
}));

// Not a full admin: the Voice sections show disabled and fetch nothing.
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ isAdmin: false }),
}));

jest.mock("@/lib/voice/hooks", () => ({
  useVoiceProviders: () => ({
    providers: [],
    isLoading: false,
    error: undefined,
    refresh: jest.fn(),
  }),
}));

jest.mock("@/lib/analytics/hooks", () => ({
  PHFeatureFlag: { LANGUAGE_MODEL_CONFIGURATION_DISABLED: "disabled" },
  usePHFeatureFlag: () => false,
}));

jest.mock("@/views/admin/CostOverridesPanel", () => ({
  __esModule: true,
  default: () => null,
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
        effectiveDisplayName: "GPT-6 Sol",
        is_visible: true,
        max_input_tokens: null,
        supports_image_input: true,
        supports_reasoning: false,
      },
      {
        id: 12,
        name: "gpt-6-luna",
        display_name: "GPT-6 Luna",
        effectiveDisplayName: "GPT-6 Luna",
        is_visible: false,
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

let currentProviders = providers;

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
      effectiveDisplayName: "Search Mini",
      is_visible: false,
      max_input_tokens: null,
      supports_image_input: false,
      supports_reasoning: false,
    },
  ],
});

describe("LanguageModelsPage", () => {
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
      if (input === SWR_KEYS.llmRouterModels) return new Response("[]");
      // The defaults confirmation waits for its candidate list.
      if (input === SWR_KEYS.adminLlmProvidersWithImageModels) {
        return new Response(JSON.stringify({ providers: currentProviders }));
      }
      if (input === SWR_KEYS.imageGenConfig) return new Response("[]");
      throw new Error(`Unexpected request: ${String(input)}`);
    });
  });
  afterEach(() => jest.restoreAllMocks());

  test("keeps hidden models out of chat defaults", async () => {
    const user = setupUser();
    render(<LanguageModelsPage />);
    await screen.findByDisplayValue("GPT-6 Sol");
    expect(screen.queryByText("Task-specific models")).not.toBeInTheDocument();
    expect(screen.queryByText("Optional task models")).not.toBeInTheDocument();
    expect(screen.queryByText("Fast background model")).not.toBeInTheDocument();
    await user.click(screen.getByDisplayValue("GPT-6 Sol"));
    expect(
      screen.getByRole("option", { name: /^GPT-6 Sol$/ })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("option", { name: /GPT-6 Luna/ })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("option", { name: /Search Mini/ })
    ).not.toBeInTheDocument();
  });
});

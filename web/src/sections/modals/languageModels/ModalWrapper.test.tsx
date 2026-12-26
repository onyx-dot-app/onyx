import { act, render, screen, setupUser } from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import OpenAIModal from "@/sections/modals/languageModels/OpenAIModal";
import type {
  LLMProviderView,
  ModelConfiguration,
  WellKnownLLMProviderDescriptor,
} from "@/lib/languageModels/types";

// The known-models request stays pending until a test resolves it.
let mockCatalog: WellKnownLLMProviderDescriptor | null = null;
const mockCatalogListeners = new Set<() => void>();

jest.mock("@/lib/languageModels/hooks", () => {
  const { useSyncExternalStore } = jest.requireActual("react");
  return {
    ...jest.requireActual("@/lib/languageModels/hooks"),
    useWellKnownLLMProvider: () => {
      const wellKnownLLMProvider = useSyncExternalStore(
        (listener: () => void) => {
          mockCatalogListeners.add(listener);
          return () => mockCatalogListeners.delete(listener);
        },
        () => mockCatalog
      );
      return {
        wellKnownLLMProvider,
        isLoading: wellKnownLLMProvider === null,
        error: undefined,
      };
    },
    useAdminLanguageModels: () => ({ defaultText: undefined }),
  };
});

// The lists the modal reads load empty.
jest.mock("swr", () => ({
  ...jest.requireActual("swr"),
  __esModule: true,
  default: () => ({ data: undefined, error: undefined, isLoading: false }),
  useSWRConfig: () => ({ mutate: jest.fn() }),
}));

function model(name: string, isEnabled: boolean): ModelConfiguration {
  return {
    name,
    display_name: null,
    is_enabled: isEnabled,
    max_input_tokens: null,
    supports_chat: true,
    supports_image_input: false,
    supports_reasoning: false,
  };
}

function resolveCatalog(knownModels: ModelConfiguration[]) {
  act(() => {
    mockCatalog = {
      name: "openai",
      known_models: knownModels,
      recommended_default_model: null,
    };
    mockCatalogListeners.forEach((listener) => listener());
  });
}

const savedProvider: LLMProviderView = {
  id: 3,
  name: "Saved OpenAI",
  provider: "openai",
  purpose: "chat",
  api_key: "sk-****abcd",
  api_base: null,
  api_version: null,
  custom_config: null,
  deployment_name: null,
  is_public: true,
  is_auto_mode: false,
  groups: [],
  personas: [],
  model_configurations: [model("saved-model", true)],
};

beforeEach(() => {
  mockCatalog = null;
  mockCatalogListeners.clear();
});

describe("provider modal before the known models load", () => {
  it("accepts input at once and adds the known models when they arrive", async () => {
    render(<OpenAIModal />);
    const user = setupUser({
      pointerEventsCheck: PointerEventsCheckLevel.Never,
    });

    await user.type(screen.getByLabelText(/API key/i), "sk-typed");
    await user.type(screen.getByLabelText(/display name/i), "Typed Name");
    expect(screen.getByRole("status")).toBeInTheDocument();

    resolveCatalog([model("known-model", true)]);

    expect(await screen.findByText("known-model")).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.getByLabelText(/API key/i)).toHaveValue("sk-typed");
    expect(screen.getByLabelText(/display name/i)).toHaveValue("Typed Name");
  });

  it("keeps an edit pristine when the known models arrive", async () => {
    render(<OpenAIModal existingLlmProvider={savedProvider} />);
    expect(screen.getByLabelText(/display name/i)).toHaveValue("Saved OpenAI");

    resolveCatalog([model("known-model", false)]);

    expect(await screen.findByText("known-model")).toBeInTheDocument();
    expect(screen.getByText("saved-model")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Update" })).toBeDisabled();
  });

  it("keeps an edit pristine when a known model becomes the test model", async () => {
    const imageOnly: LLMProviderView = {
      ...savedProvider,
      model_configurations: [
        {
          ...model("saved-image-model", true),
          supports_chat: false,
          supports_image_generation: true,
        },
      ],
    };
    render(<OpenAIModal existingLlmProvider={imageOnly} />);

    resolveCatalog([model("known-chat-model", true)]);

    expect(await screen.findByText("known-chat-model")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Update" })).toBeDisabled();
  });

  it("shows the shimmer, then one quiet line with no search for no models", async () => {
    render(<OpenAIModal />);
    expect(screen.getByRole("status")).toBeInTheDocument();
    expect(
      screen.queryByPlaceholderText("Search models")
    ).not.toBeInTheDocument();

    resolveCatalog([]);

    expect(
      await screen.findByText(
        "Enter the provider's details to load its models."
      )
    ).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.queryByText("No models")).not.toBeInTheDocument();
    expect(
      screen.queryByPlaceholderText("Search models")
    ).not.toBeInTheDocument();
  });
});

import { render, screen, setupUser } from "@tests/setup/test-utils";
import ReadOnlyComposer from "@/sections/input/ReadOnlyComposer";
import type { AppInputBarProps } from "@/sections/input/AppInputBar";
import type { MinimalAgent } from "@/lib/agents/types";
import type { LLMProviderDescriptor } from "@/lib/languageModels/types";
import { makeProvider } from "@tests/setup/llmProviderTestUtils";

const mockProviders: LLMProviderDescriptor[] = [
  makeProvider({
    name: "Provider",
    provider: "openai",
    model_configurations: [
      ["model-1", "Model A", 1],
      ["model-2", "Model B", 2],
    ].map(([name, display_name, id]) => ({
      id: id as number,
      name: name as string,
      display_name: display_name as string,
      is_enabled: true,
      max_input_tokens: 128000,
      supports_image_input: false,
      supports_reasoning: true,
    })),
  }),
];
const mockUpdateCurrentLlm = jest.fn();
jest.mock("@/lib/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/hooks")>("@/lib/hooks"),
  useLlmManager: () => ({
    currentLlm: {
      name: "Provider",
      provider: "openai",
      // The agent's default is not the first model of the list
      modelName: "model-2",
      modelConfigurationId: 2,
    },
    updateCurrentLlm: mockUpdateCurrentLlm,
    llmProviders: mockProviders,
    isLoadingProviders: false,
    hasAnyProvider: true,
  }),
}));
jest.mock("@/lib/tools/hooks", () => ({
  useToolConfiguration: () => ({ optionsLoaded: true }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ multi_model_chat_enabled: true }),
}));
jest.mock("@/lib/languageModels/hooks", () => ({
  useLanguageModelsForCurrentAgent: () => ({
    llmProviders: mockProviders,
    isLoading: false,
  }),
}));
jest.mock("@/lib/languageModels/useProviderNames", () => ({
  useProviderNames:
    () => (entry: { productName: string; companyName: string }) =>
      entry,
}));
// The real module pulls in provider modals through a circular import. A
// plain model name, as a shared chat gives, parses to no descriptor.
jest.mock("@/lib/languageModels/utils", () => ({
  parseLlmDescriptor: () => ({ name: "", provider: "", modelName: "" }),
  getModelIcon: () =>
    function MockModelIcon() {
      return null;
    },
}));
let mockInputBar: AppInputBarProps | null = null;
jest.mock("@/sections/input/AppInputBar", () => ({
  __esModule: true,
  default: (props: AppInputBarProps) => {
    mockInputBar = props;
    return <div data-testid="app-input-bar" />;
  },
}));

const agent = { id: 3, tools: [] } as unknown as MinimalAgent;

beforeEach(() => {
  mockInputBar = null;
  mockUpdateCurrentLlm.mockClear();
});

test("shows the chat's model, locked, and leaves the model choice alone", async () => {
  // An answer saves its model's label, not its name
  render(<ReadOnlyComposer agent={agent} modelName="Model A" />);

  const pill = screen.getByRole("button", { name: /Model A/ });
  expect(pill).toBeDisabled();
  expect(screen.getByRole("button", { name: /add/i })).toBeDisabled();
  await setupUser().click(pill);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(mockUpdateCurrentLlm).not.toHaveBeenCalled();

  await setupUser().hover(screen.getByTestId("model-selector"));
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "Only the owner of this chat can change models."
  );

  expect(mockInputBar?.disabled).toBe(true);
  expect(mockInputBar?.lockedTooltip).toBe(
    "Only the owner of this chat can send messages."
  );
  expect(mockInputBar?.persistDraft).toBe(false);
  expect(mockInputBar?.llmManager.currentLlm.modelName).toBe("model-1");
});

test("without a model the viewer has, shows the agent's default", () => {
  render(<ReadOnlyComposer agent={agent} modelName="gone-model" />);
  expect(screen.getByRole("button", { name: /Model B/ })).toBeDisabled();
});

test("shows the chat's model by its name", () => {
  render(<ReadOnlyComposer agent={agent} modelName="model-1" />);
  expect(screen.getByRole("button", { name: /Model A/ })).toBeDisabled();
});

test("puts its children over the input bar", () => {
  render(
    <ReadOnlyComposer agent={agent} modelName={null}>
      <span>Start</span>
    </ReadOnlyComposer>
  );
  expect(screen.getByText("Start")).toBeInTheDocument();
});

import { render, screen } from "@tests/setup/test-utils";
import TaskAgentModelFields from "@/sections/scheduledTasks/TaskAgentModelFields";

const mockAgents = [
  { id: 0, name: "Assistant", default_model_configuration_id: null },
  { id: 5, name: "Research", default_model_configuration_id: 42 },
];
let mockAgentModel: { displayName: string } | null = null;
let mockAgentsError: Error | undefined;
let mockModelPaging: { hasMore: boolean } | undefined;
beforeEach(() => {
  mockAgentModel = null;
  mockAgentsError = undefined;
  mockModelPaging = undefined;
});
jest.mock("@/lib/agents/hooks", () => ({
  useAgents: () =>
    mockAgentsError
      ? { agents: [], isLoading: false, error: mockAgentsError }
      : { agents: mockAgents, isLoading: false },
}));
jest.mock("@/lib/languageModels/hooks", () => ({
  useLanguageModelsForAgent: () => ({
    llmProviders: [],
    isLoading: false,
    modelPaging: mockModelPaging,
  }),
  useLanguageModels: () => ({ llmProviders: [], defaultText: null }),
}));
jest.mock("@/lib/languageModels/options", () => ({
  filterModelConfigurations: () => [],
  findDefaultModelDisplayName: () => "Workspace model",
  findLlmOptionById: () => mockAgentModel,
  toSelectValue: (id: number) => String(id),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ hide_provider_grouping: false }),
}));
jest.mock("@/lib/languageModels/components", () => ({
  SimpleModelSelector: ({
    globalDefault,
    value,
    selectedFallback,
  }: {
    globalDefault: { description: string };
    value: number | null;
    selectedFallback?: { value: string; title: string };
  }) => (
    <>
      <output data-testid="model-value">{String(value)}</output>
      <output data-testid="default-model">{globalDefault.description}</output>
      <output data-testid="selected-model">
        {selectedFallback
          ? `${selectedFallback.value}: ${selectedFallback.title}`
          : ""}
      </output>
    </>
  ),
}));

const onUnavailable = jest.fn();
beforeEach(() => onUnavailable.mockClear());

function renderFields(
  personaId: number | null,
  modelConfigurationId: number | null = null,
  savedModel: { id: number; name: string } | null = null
) {
  render(
    <TaskAgentModelFields
      personaId={personaId}
      modelConfigurationId={modelConfigurationId}
      savedModel={savedModel}
      onChange={jest.fn()}
      onUnavailable={onUnavailable}
    />
  );
}

it("shows a saved agent that is not in the list as the default agent", () => {
  renderFields(9);

  expect(screen.getByRole("combobox")).toHaveValue("Default agent");
  // The choice takes the default, so a save or a pick of Default uses it.
  expect(onUnavailable).toHaveBeenCalledWith({
    personaId: null,
    modelConfigurationId: null,
  });
});

it("shows a saved model by its name before the list loads it", () => {
  renderFields(null, 7, { id: 7, name: "GPT-4.1" });

  expect(screen.getByTestId("model-value")).toHaveTextContent("7");
  expect(screen.getByTestId("selected-model")).toHaveTextContent("7: GPT-4.1");
  expect(onUnavailable).not.toHaveBeenCalled();
});

it("shows a deleted saved model as the default", () => {
  renderFields(null, 77);

  expect(screen.getByTestId("model-value")).toHaveTextContent("null");
  expect(onUnavailable).toHaveBeenCalledWith({
    personaId: null,
    modelConfigurationId: null,
  });
});

it("keeps a saved agent when the agent list fails to load", () => {
  mockAgentsError = new Error("failed");
  renderFields(5);

  expect(onUnavailable).not.toHaveBeenCalled();
});

it("keeps a saved model that a later page of the list can have", () => {
  mockModelPaging = { hasMore: true };
  renderFields(null, 77);

  expect(screen.getByTestId("model-value")).toHaveTextContent("77");
  expect(onUnavailable).not.toHaveBeenCalled();
});

it("shows the workspace model for the default agent", () => {
  renderFields(null);

  expect(screen.getByRole("combobox")).toHaveValue("Default agent");
  expect(screen.getByTestId("default-model")).toHaveTextContent(
    "Workspace model"
  );
});

it("shows the model of an agent", () => {
  mockAgentModel = { displayName: "Claude Opus" };
  renderFields(5);

  expect(screen.getByTestId("default-model")).toHaveTextContent("Claude Opus");
});

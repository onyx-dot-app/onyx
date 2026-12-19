import { render, screen } from "@tests/setup/test-utils";
import TaskAgentModelFields from "@/sections/scheduledTasks/TaskAgentModelFields";

const mockAgents = [
  { id: 0, name: "Assistant", default_model_configuration_id: null },
  // An agent whose model the owner cannot use: the agent's model list
  // does not have it.
  { id: 5, name: "Research", default_model_configuration_id: 42 },
];
let mockAgentProviders: {
  model_configurations: { id: number; is_enabled: boolean }[];
}[] = [];
let mockAgentModel: { displayName: string } | null = null;
beforeEach(() => {
  mockAgentProviders = [];
  mockAgentModel = null;
});
jest.mock("@/lib/agents/hooks", () => ({
  useAgents: () => ({ agents: mockAgents, isLoading: false }),
}));
jest.mock("@/lib/languageModels/hooks", () => ({
  useLanguageModelsForAgent: () => ({
    llmProviders: mockAgentProviders,
    isLoading: false,
    modelPaging: undefined,
  }),
  useLanguageModels: () => ({ llmProviders: [], defaultText: null }),
}));
const mockKeptModels: (number | null)[] = [];
jest.mock("@/lib/languageModels/options", () => ({
  filterModelConfigurations: (
    _providers: unknown,
    { keep }: { keep: number | null }
  ) => {
    mockKeptModels.push(keep);
    return [];
  },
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
    selectedFallback,
    emptyText,
  }: {
    globalDefault: { description: string };
    selectedFallback?: { value: string; title: string };
    emptyText?: string;
  }) => (
    <>
      <output data-testid="empty-text">{emptyText ?? ""}</output>
      <output data-testid="default-model">{globalDefault.description}</output>
      <output data-testid="selected-model">
        {selectedFallback
          ? `${selectedFallback.value}: ${selectedFallback.title}`
          : ""}
      </output>
    </>
  ),
}));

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
    />
  );
}

it("shows a saved agent that the owner cannot use as unavailable, with no fallback model", () => {
  renderFields(9);

  expect(screen.getByRole("combobox")).toHaveValue("Unavailable agent");
  expect(screen.getByTestId("default-model")).toHaveTextContent(
    "The agent is unavailable."
  );
  // The model list is empty because of the agent, not of the models.
  expect(screen.getByTestId("empty-text")).toHaveTextContent(
    "Select an available agent to see its models."
  );
});

it("shows a saved model that an admin turned off as unavailable", () => {
  mockAgentProviders = [
    { model_configurations: [{ id: 7, is_enabled: false }] },
  ];
  mockKeptModels.length = 0;
  renderFields(null, 7, { id: 7, name: "GPT-4.1" });

  expect(screen.getByTestId("selected-model")).toHaveTextContent(
    "7: Unavailable model"
  );
  // The turned-off model is not offered as a choice.
  expect(mockKeptModels).toEqual([null]);
});

it("shows a saved model that is on by its name", () => {
  mockAgentProviders = [
    { model_configurations: [{ id: 7, is_enabled: true }] },
  ];
  mockKeptModels.length = 0;
  renderFields(null, 7, { id: 7, name: "GPT-4.1" });

  expect(screen.getByTestId("selected-model")).toHaveTextContent("7: GPT-4.1");
  expect(mockKeptModels).toEqual([7]);
});

it("shows the workspace model for the default agent", () => {
  renderFields(null);

  expect(screen.getByRole("combobox")).toHaveValue("Default agent");
  expect(screen.getByTestId("default-model")).toHaveTextContent(
    "Workspace model"
  );
});

it("shows the model of an agent as unavailable when the owner cannot use it", () => {
  renderFields(5);

  expect(screen.getByTestId("default-model")).toHaveTextContent(
    "The model of the agent is unavailable."
  );
});

it("keeps a deleted saved model selected as unavailable", () => {
  renderFields(null, 77);

  expect(screen.getByTestId("selected-model")).toHaveTextContent(
    "77: Unavailable model"
  );
});

it("shows the model of an agent as unavailable when an admin turned it off", () => {
  mockAgentProviders = [
    { model_configurations: [{ id: 42, is_enabled: false }] },
  ];
  mockAgentModel = { displayName: "Claude Opus" };
  renderFields(5);

  expect(screen.getByTestId("default-model")).toHaveTextContent(
    "The model of the agent is unavailable."
  );
});

it("shows the enabled model of an agent", () => {
  mockAgentProviders = [
    { model_configurations: [{ id: 42, is_enabled: true }] },
  ];
  mockAgentModel = { displayName: "Claude Opus" };
  renderFields(5);

  expect(screen.getByTestId("default-model")).toHaveTextContent("Claude Opus");
});

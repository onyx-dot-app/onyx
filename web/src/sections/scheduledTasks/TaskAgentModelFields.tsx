"use client";

import { useTranslations } from "next-intl";
import { InputSingleSelect } from "@opal/components";
import type { SelectOption } from "@opal/components/inputs/dropdowns/types";
import { InputVertical } from "@opal/layouts";
import { useAgents } from "@/lib/agents/hooks";
import { DEFAULT_AGENT_ID } from "@/lib/constants";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import {
  useLanguageModels,
  useLanguageModelsForAgent,
} from "@/lib/languageModels/hooks";
import {
  filterModelConfigurations,
  findDefaultModelDisplayName,
  findLlmOptionById,
  toSelectValue,
} from "@/lib/languageModels/options";
import { useSettings } from "@/lib/settings/hooks";

/** The select value of the default agent. */
const DEFAULT_AGENT_VALUE = "default";

export interface AgentModelChoice {
  /** Null: the default agent. */
  personaId: number | null;
  /** Null: the agent's model, else the default model. */
  modelConfigurationId: number | null;
}

interface TaskAgentModelFieldsProps extends AgentModelChoice {
  /** The saved model with its name, for a model list that has not loaded it. */
  savedModel: { id: number; name: string } | null;
  onChange: (next: AgentModelChoice) => void;
}

/** The agent of each run, and a model from the agent's model list. */
export default function TaskAgentModelFields({
  personaId,
  modelConfigurationId,
  savedModel,
  onChange,
}: TaskAgentModelFieldsProps) {
  const t = useTranslations("scheduledTasks.editor.fields");
  const { agents, isLoading: agentsLoading } = useAgents();
  const { hide_provider_grouping: hideProviderGrouping } = useSettings();
  const {
    llmProviders: agentProviders,
    isLoading: modelsLoading,
    modelPaging,
  } = useLanguageModelsForAgent(personaId ?? DEFAULT_AGENT_ID);
  const { llmProviders: globalProviders, defaultText } = useLanguageModels();
  const agent = agents.find(
    (candidate) => candidate.id === (personaId ?? DEFAULT_AGENT_ID)
  );
  // A lost share or a deleted agent leaves a saved agent that the owner
  // cannot use: its runs fail, so the form says so.
  const agentUnavailable =
    personaId !== null &&
    personaId !== DEFAULT_AGENT_ID &&
    !agentsLoading &&
    agent === undefined;
  const agentOptions: SelectOption[] = [
    { value: DEFAULT_AGENT_VALUE, title: t("agent.default") },
    ...agents
      .filter((candidate) => candidate.id !== DEFAULT_AGENT_ID)
      .map((candidate) => ({
        value: String(candidate.id),
        title: candidate.name,
      })),
    ...(agentUnavailable
      ? [
          {
            value: String(personaId),
            title: t("agent.unavailable"),
            disabled: true,
          },
        ]
      : []),
  ];

  // A run refuses a model that an admin turned off, though the agent's
  // list still has it, so the form shows it as unavailable.
  const enabledById = new Map(
    (agentProviders ?? []).flatMap((provider) =>
      provider.model_configurations.map(
        (model) => [model.id, model.is_enabled] as const
      )
    )
  );
  // With no task model, a run uses the agent's model, else the default.
  const agentModelId = agent?.default_model_configuration_id ?? null;
  const agentModel = findLlmOptionById(agentProviders, agentModelId);
  const agentModelUnavailable =
    agentModelId !== null &&
    !modelsLoading &&
    (agentModel === null || !enabledById.get(agentModelId));
  const defaultModelName = agentUnavailable
    ? t("model.agentUnavailable")
    : agentModelUnavailable
      ? t("model.agentModelUnavailable")
      : (agentModel?.displayName ??
        findDefaultModelDisplayName(globalProviders, defaultText));
  const selectedModelOff =
    modelConfigurationId !== null &&
    enabledById.get(modelConfigurationId) === false;
  // A deleted model keeps its id on the task, with no name.
  const selectedFallback: SelectOption | undefined =
    savedModel && !selectedModelOff
      ? { value: toSelectValue(savedModel.id), title: savedModel.name }
      : modelConfigurationId !== null
        ? {
            value: toSelectValue(modelConfigurationId),
            title: t("model.unavailable"),
            disabled: true,
          }
        : undefined;

  return (
    <>
      <InputVertical
        withLabel="scheduled-task-agent"
        title={t("agent.label")}
        description={t("agent.description")}
      >
        <InputSingleSelect
          id="scheduled-task-agent"
          value={
            personaId === null || personaId === DEFAULT_AGENT_ID
              ? DEFAULT_AGENT_VALUE
              : String(personaId)
          }
          defaultOption={DEFAULT_AGENT_VALUE}
          onValueChange={(value) =>
            onChange({
              personaId: value === DEFAULT_AGENT_VALUE ? null : Number(value),
              // Another agent can have other models, so the model resets.
              modelConfigurationId: null,
            })
          }
          options={agentOptions}
          search
          disabled={agentsLoading}
          placeholder={t("agent.label")}
          data-testid="scheduled-task-agent"
        />
      </InputVertical>
      <InputVertical
        withLabel="scheduled-task-model"
        title={t("model.label")}
        description={t("model.description")}
      >
        <SimpleModelSelector
          id="scheduled-task-model"
          nullable
          globalDefault={{
            label: t("model.default"),
            description: defaultModelName,
          }}
          providers={filterModelConfigurations(agentProviders ?? [], {
            keep: selectedModelOff ? null : modelConfigurationId,
          })}
          value={modelConfigurationId}
          selectedFallback={selectedFallback}
          grouped={!hideProviderGrouping}
          modelPaging={modelPaging}
          emptyText={
            agentUnavailable ? t("model.noModelsAgentUnavailable") : undefined
          }
          disabled={modelsLoading}
          onChange={(next) =>
            onChange({ personaId, modelConfigurationId: next })
          }
          aria-label={t("model.label")}
        />
      </InputVertical>
    </>
  );
}

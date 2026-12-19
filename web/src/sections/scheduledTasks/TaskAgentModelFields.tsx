"use client";

import { useMemo } from "react";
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

interface TaskAgentModelFieldsProps {
  /** Null: the default agent. */
  personaId: number | null;
  /** Null: the agent's model, else the default model. */
  modelConfigurationId: number | null;
  /** The model that the task has saved, with its name, so the select
   *  shows it while the model list has not loaded that model. */
  savedModel: { id: number; name: string } | null;
  onChange: (next: {
    personaId: number | null;
    modelConfigurationId: number | null;
  }) => void;
}

/**
 * The agent and the model of each run of a task, with the pickers that
 * chat and the agent editor use. The model list is the one of the chosen
 * agent, so a model that the agent cannot use does not show.
 */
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
  // A lost share or a deleted agent leaves a saved agent that the owner cannot
  // use: its runs fail, so the form says so and shows no fallback model.
  const agentUnavailable =
    personaId !== null &&
    personaId !== DEFAULT_AGENT_ID &&
    !agentsLoading &&
    agent === undefined;

  const agentOptions = useMemo(
    () => [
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
    ],
    [agents, agentUnavailable, personaId, t]
  );

  // The model that no choice runs: the agent's own, else the default.
  const agentModel = findLlmOptionById(
    agentProviders,
    agent?.default_model_configuration_id ?? null
  );
  // A run checks the agent's model and fails when the owner cannot use it,
  // so only an agent with no model of its own runs the workspace default.
  // The lookup also finds a model that an admin turned off; a run refuses it.
  const agentModelEnabled = (agentProviders ?? []).some((provider) =>
    provider.model_configurations.some(
      (model) =>
        model.id === agent?.default_model_configuration_id && model.is_enabled
    )
  );
  const agentModelUnavailable =
    agent?.default_model_configuration_id != null &&
    !modelsLoading &&
    (agentModel === null || !agentModelEnabled);
  const defaultModelName = agentUnavailable
    ? t("model.agentUnavailable")
    : agentModelUnavailable
      ? t("model.agentModelUnavailable")
      : (agentModel?.displayName ??
        findDefaultModelDisplayName(globalProviders, defaultText));

  // A model that an admin turned off stays in the agent's list, but a run
  // refuses it, so it shows as unavailable, as a deleted model does.
  const selectedModelOff =
    modelConfigurationId !== null &&
    (agentProviders ?? []).some((provider) =>
      provider.model_configurations.some(
        (model) => model.id === modelConfigurationId && !model.is_enabled
      )
    );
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

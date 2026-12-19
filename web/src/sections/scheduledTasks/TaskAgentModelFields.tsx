"use client";

import { useEffect } from "react";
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
  /** A saved agent or model is not in its list; `next` is the default that
   *  the form shows instead. */
  onUnavailable: (next: AgentModelChoice) => void;
}

/** The agent of each run, and a model from the agent's model list. */
export default function TaskAgentModelFields({
  personaId,
  modelConfigurationId,
  savedModel,
  onChange,
  onUnavailable,
}: TaskAgentModelFieldsProps) {
  const t = useTranslations("scheduledTasks.editor.fields");
  const { agents, isLoading: agentsLoading, error: agentsError } = useAgents();
  const { hide_provider_grouping: hideProviderGrouping } = useSettings();
  const {
    llmProviders: agentProviders,
    isLoading: modelsLoading,
    error: modelsError,
    modelPaging,
  } = useLanguageModelsForAgent(personaId ?? DEFAULT_AGENT_ID);
  const { llmProviders: globalProviders, defaultText } = useLanguageModels();
  const agent = agents.find(
    (candidate) => candidate.id === (personaId ?? DEFAULT_AGENT_ID)
  );
  const agentOptions: SelectOption[] = [
    { value: DEFAULT_AGENT_VALUE, title: t("agent.default") },
    ...agents
      .filter((candidate) => candidate.id !== DEFAULT_AGENT_ID)
      .map((candidate) => ({
        value: String(candidate.id),
        title: candidate.name,
      })),
  ];

  // With no task model, a run uses the agent's model, else the default.
  const defaultModelName =
    findLlmOptionById(
      agentProviders,
      agent?.default_model_configuration_id ?? null
    )?.displayName ?? findDefaultModelDisplayName(globalProviders, defaultText);
  // Only a full list shows that a saved model is gone; a model past the
  // loaded pages keeps its id.
  const modelListComplete =
    !modelsLoading &&
    !modelsError &&
    agentProviders !== undefined &&
    !modelPaging?.hasMore;
  const shownModelId =
    !modelListComplete ||
    savedModel?.id === modelConfigurationId ||
    findLlmOptionById(agentProviders, modelConfigurationId)
      ? modelConfigurationId
      : null;
  const agentGone =
    !agentsLoading &&
    !agentsError &&
    personaId !== null &&
    personaId !== DEFAULT_AGENT_ID &&
    agent === undefined;
  const modelGone = modelConfigurationId !== null && shownModelId === null;
  // The choice takes the default that the form shows, so a pick of Default
  // and a save use it.
  useEffect(() => {
    if (agentGone) {
      onUnavailable({ personaId: null, modelConfigurationId: null });
    } else if (modelGone) {
      onUnavailable({ personaId, modelConfigurationId: null });
    }
  }, [agentGone, modelGone, personaId, onUnavailable]);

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
            agent && agent.id !== DEFAULT_AGENT_ID
              ? String(agent.id)
              : DEFAULT_AGENT_VALUE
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
            keep: shownModelId,
          })}
          value={shownModelId}
          selectedFallback={
            savedModel
              ? { value: toSelectValue(savedModel.id), title: savedModel.name }
              : undefined
          }
          grouped={!hideProviderGrouping}
          modelPaging={modelPaging}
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

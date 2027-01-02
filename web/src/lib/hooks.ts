"use client";

import type { DefaultModel } from "@onyx-ai/shared/api";
import {
  DocumentBoostStatus,
  Tag,
  UserGroup,
  ConnectorStatus,
  ConnectorIndexingStatusLiteResponse,
  IndexingStatusRequest,
} from "@/lib/types";
import { getConfiguredSources } from "@/lib/connectors/utils";
import { SourceMetadata, ValidSources } from "@/lib/connectors/types/source";
import useSWR, { mutate, useSWRConfig } from "swr";
import { errorHandlingFetcher } from "./fetcher";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { InputDateRangePickerValue } from "@opal/components";
import {
  getProviderOverrideForAgent,
  parseLlmDescriptor,
  structureValue,
} from "@/lib/languageModels/utils";
import { ChatSession } from "@/app/app/types";
import { useSettings } from "@/lib/settings/hooks";
import { MinimalAgent } from "@/lib/agents/types";
import {
  LLMProviderDescriptor,
  ModelPaging,
  ReasoningEffortOverride,
} from "@/lib/languageModels/types";
import { isAnthropic } from "@/lib/languageModels/svc";
import { DEFAULT_AGENT_ID, NEXT_PUBLIC_CLOUD_ENABLED } from "./constants";
import { useUser } from "@/providers/UserProvider";
import { SEARCH_TOOL_ID } from "@/lib/tools/constants";
import {
  updateReasoningEffortForChatSession,
  updateLlmOverrideForChatSession,
  updateTemperatureOverrideForChatSession,
} from "@/app/app/services/lib";
import {
  useLanguageModels,
  useLanguageModelsForAgent,
} from "@/lib/languageModels/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { userGroupListUrl } from "@/hooks/useGroups";

const buildReactedDocsUrl = (ascending: boolean, limit: number) => {
  return `/api/manage/admin/doc-boosts?ascending=${ascending}&limit=${limit}`;
};

export const useMostReactedToDocuments = (
  ascending: boolean,
  limit: number
) => {
  const url = buildReactedDocsUrl(ascending, limit);
  const swrResponse = useSWR<DocumentBoostStatus[]>(url, errorHandlingFetcher);

  return {
    ...swrResponse,
    refreshDocs: () => mutate(url),
  };
};

export const useConnectorIndexingStatusWithPagination = (
  filters: Omit<IndexingStatusRequest, "source" | "source_to_page"> = {},
  refreshInterval = 30000,
  enabled: boolean = true
) => {
  const { mutate } = useSWRConfig();
  const [sourcePages, setSourcePages] = useState<Record<ValidSources, number>>(
    {} as Record<ValidSources, number>
  );
  const [mergedData, setMergedData] = useState<
    ConnectorIndexingStatusLiteResponse[]
  >([]);
  const [sourceLoadingStates, setSourceLoadingStates] = useState<
    Record<ValidSources, boolean>
  >({} as Record<ValidSources, boolean>);

  const sourcePagesRef = useRef(sourcePages);
  useLayoutEffect(() => {
    sourcePagesRef.current = sourcePages;
  }, [sourcePages]);

  const mainRequest: IndexingStatusRequest = useMemo(
    () => ({
      secondary_index: false,
      access_type_filters: [],
      last_status_filters: [],
      docs_count_operator: null,
      docs_count_value: null,
      ...filters,
    }),
    [filters]
  );

  const swrKey = enabled
    ? [SWR_KEYS.indexingStatus, JSON.stringify(mainRequest)]
    : null;

  const { data, isLoading, isValidating, error } = useSWR<
    ConnectorIndexingStatusLiteResponse[]
  >(
    swrKey,
    () => fetchConnectorIndexingStatus(mainRequest, sourcePagesRef.current),
    {
      refreshInterval,
    }
  );

  useEffect(() => {
    if (data) {
      setMergedData(data);
    }
  }, [data]);

  const handlePageChange = useCallback(
    async (source: ValidSources, page: number) => {
      setSourcePages((prev) => ({ ...prev, [source]: page }));

      const sourceRequest: IndexingStatusRequest = {
        ...filters,
        source: source,
        source_to_page: { [source]: page } as Record<ValidSources, number>,
      };
      setSourceLoadingStates((prev) => ({ ...prev, [source]: true }));

      try {
        const sourceData = await fetchConnectorIndexingStatus(sourceRequest);
        if (sourceData && sourceData.length > 0) {
          setMergedData((prevData) =>
            prevData
              .map((existingSource) =>
                existingSource.source === source
                  ? sourceData[0]
                  : existingSource
              )
              .filter(
                (item): item is ConnectorIndexingStatusLiteResponse =>
                  item !== undefined
              )
          );
        }
      } catch (error) {
        console.error(
          `Failed to fetch page ${page} for source ${source}:`,
          error
        );
      } finally {
        setSourceLoadingStates((prev) => ({ ...prev, [source]: false }));
      }
    },
    [filters]
  );

  const refreshAllData = useCallback(() => {
    if (swrKey) mutate(swrKey);
  }, [mutate, swrKey]);

  const resetPagination = useCallback(() => {
    setSourcePages({} as Record<ValidSources, number>);
  }, []);

  return {
    data: mergedData,
    isLoading,
    isValidating,
    error,
    handlePageChange,
    sourcePages,
    sourceLoadingStates,
    refreshAllData,
    resetPagination,
  };
};

export const useConnectorStatus = (
  refreshInterval = 30000,
  enabled: boolean = true
) => {
  const { mutate } = useSWRConfig();
  const url = SWR_KEYS.adminConnectorStatus;
  const swrResponse = useSWR<ConnectorStatus<any, any>[]>(
    enabled ? url : null,
    errorHandlingFetcher,
    { refreshInterval: refreshInterval }
  );

  return {
    ...swrResponse,
    refreshIndexingStatus: enabled ? () => mutate(url) : () => {},
  };
};

export interface LlmDescriptor {
  name: string;
  provider: string;
  modelName: string;
  // Provider display names are not unique; only the id routes unambiguously.
  modelConfigurationId?: number | null;
}

export interface LlmManager {
  currentLlm: LlmDescriptor;
  updateCurrentLlm: (newOverride: LlmDescriptor) => void;
  temperature: number;
  updateTemperature: (temperature: number) => void;
  /** True once updateTemperature was called for the current session, marking
   * an explicit choice vs the 0/0.5 heuristic default. */
  temperatureExplicitlySet: boolean;
  reasoningEffort: ReasoningEffortOverride | null;
  updateReasoningEffort: (effort: ReasoningEffortOverride | null) => void;
  /** True when updates persist to a session row at selection time. */
  hasBoundSession: boolean;
  /** Ensure the session row reflects the local override selections. No-op
   * when the session is bound and every selection is confirmed persisted.
   * Safe to call through a stale reference: reads the selections as last
   * rendered. Throws when a write fails, leaving the overrides unconfirmed
   * for retry. */
  persistOverrides: (sessionId: string) => Promise<void>;
  updateModelOverrideBasedOnChatSession: (chatSession?: ChatSession) => void;
  imageFilesPresent: boolean;
  updateImageFilesPresent: (present: boolean) => void;
  activeAgent: MinimalAgent | null;
  maxTemperature: number;
  /** True only when an override was set locally or is stored on the session. */
  hasTemperatureOverride: boolean;
  llmProviders: LLMProviderDescriptor[] | undefined;
  /** Pages in the models `llmProviders` left out, for pickers fed that list. */
  modelPaging: ModelPaging;
  isLoadingProviders: boolean;
  hasAnyProvider: boolean;
}

export function getDefaultLlmDescriptor(
  llmProviders: LLMProviderDescriptor[],
  defaultText?: DefaultModel | null
): LlmDescriptor | null {
  if (defaultText) {
    const provider = llmProviders.find((p) => p.id === defaultText.provider_id);
    if (provider) {
      return {
        name: provider.name ?? "",
        provider: provider.provider,
        modelName: defaultText.model_name,
        modelConfigurationId: provider.model_configurations.find(
          (m) => m.name === defaultText.model_name
        )?.id,
      };
    }
  }
  // Fallback: first provider with visible models
  const firstLlmProvider = llmProviders.find(
    (provider) => provider.model_configurations.length > 0
  );
  if (firstLlmProvider) {
    const firstModel = firstLlmProvider.model_configurations.find(
      (m) => m.is_enabled
    );
    return {
      name: firstLlmProvider.name ?? "",
      provider: firstLlmProvider.provider,
      modelConfigurationId: firstModel?.id,
      modelName: firstModel?.name ?? "",
    };
  }
  return null;
}

/** The providers hold this model, and the admin turned it off. */
function isTurnedOffModel(
  llm: LlmDescriptor,
  llmProviders: LLMProviderDescriptor[]
): boolean {
  for (const provider of llmProviders) {
    const model = provider.model_configurations.find((config) =>
      llm.modelConfigurationId != null
        ? config.id === llm.modelConfigurationId
        : provider.provider === llm.provider &&
          (provider.name ?? "") === llm.name &&
          config.name === llm.modelName
    );
    if (model) return !model.is_enabled;
  }
  return false;
}

export function getValidLlmDescriptorForProviders(
  modelName: string | null | undefined,
  llmProviders: LLMProviderDescriptor[] | undefined | null,
  defaultText?: DefaultModel | null
): LlmDescriptor {
  // Return early if providers haven't loaded yet (undefined/null)
  // Empty arrays are valid (user has no provider access for this assistant)
  if (llmProviders === undefined || llmProviders === null) {
    return { name: "", provider: "", modelName: "" };
  }

  // A model that the admin turned off is not a valid choice any more, so a
  // saved choice of it resolves to the default.
  const offeredProviders = llmProviders.map((provider) => ({
    ...provider,
    model_configurations: provider.model_configurations.filter(
      (model) => model.is_enabled
    ),
  }));

  if (modelName) {
    const model = parseLlmDescriptor(modelName);

    if (model.modelConfigurationId != null) {
      for (const provider of offeredProviders) {
        const mc = provider.model_configurations.find(
          (config) => config.id === model.modelConfigurationId
        );
        if (mc) {
          return {
            name: provider.name ?? "",
            provider: provider.provider,
            modelName: mc.name,
            modelConfigurationId: mc.id,
          };
        }
      }
    }

    if (!(model.modelName && model.modelName.length > 0)) {
      const provider = offeredProviders.find((p) =>
        p.model_configurations
          .map((modelConfiguration) => modelConfiguration.name)
          .includes(modelName)
      );
      if (provider) {
        return {
          modelName: modelName,
          name: provider.name ?? "",
          provider: provider.provider,
          modelConfigurationId: provider.model_configurations.find(
            (mc) => mc.name === modelName
          )?.id,
        };
      }
    }

    // If we have parsed provider info, try to find that specific provider.
    // This ensures we don't incorrectly match a model to the wrong provider
    // when the same model name exists across multiple providers (e.g., gpt-6-sol in Azure and OpenAI)
    if (model.provider && model.provider.length > 0) {
      const hasModel = (p: LLMProviderDescriptor) =>
        p.model_configurations.some((mc) => mc.name === model.modelName);
      const typeMatches = offeredProviders.filter(
        (p) => p.provider === model.provider && hasModel(p)
      );
      // When multiple providers share the same type (e.g., two "anthropic"
      // providers with different API keys), prefer the one whose name matches
      // the user's explicit selection to avoid silently switching providers.
      const matchingProvider =
        typeMatches.find((p) => p.name === model.name) ?? typeMatches[0];
      if (matchingProvider) {
        return {
          ...model,
          name: matchingProvider.name ?? "",
          provider: matchingProvider.provider,
          modelConfigurationId: matchingProvider.model_configurations.find(
            (mc) => mc.name === model.modelName
          )?.id,
        };
      }
    } else {
      // Only search by model name when no provider info was parsed
      const provider = offeredProviders.find((p) =>
        p.model_configurations
          .map((modelConfiguration) => modelConfiguration.name)
          .includes(model.modelName)
      );

      if (provider) {
        return {
          ...model,
          provider: provider.provider,
          name: provider.name ?? "",
          modelConfigurationId: provider.model_configurations.find(
            (mc) => mc.name === model.modelName
          )?.id,
        };
      }
    }
  }

  // Model not found in available providers - fall back to the admin-configured
  // global default before resorting to the first provider with visible models.
  // Without this, a stale personal default (e.g. its provider was deleted)
  // would silently land on an arbitrary provider instead of the global default.
  return (
    getDefaultLlmDescriptor(llmProviders, defaultText) ?? {
      name: "",
      provider: "",
      modelName: "",
    }
  );
}

export function useLlmManager(
  currentChatSession?: ChatSession,
  activeAgent?: MinimalAgent
): LlmManager {
  const { user } = useUser();

  const {
    llmProviders: allUserProviders,
    defaultText: allUserDefaultText,
    isLoading: isLoadingAllProviders,
    modelPaging: allUserModelPaging,
  } = useLanguageModels();
  // Fetch persona-specific providers to enforce RBAC restrictions per assistant
  // Only fetch if we have an agent selected
  const personaId = activeAgent?.id !== undefined ? activeAgent.id : undefined;
  const {
    llmProviders: personaProviders,
    defaultText: personaDefaultText,
    isLoading: isLoadingPersonaProviders,
    modelPaging: personaModelPaging,
  } = useLanguageModelsForAgent(personaId);

  const llmProviders =
    personaProviders !== undefined ? personaProviders : allUserProviders;
  const defaultText =
    personaProviders !== undefined ? personaDefaultText : allUserDefaultText;
  const modelPaging =
    personaProviders !== undefined ? personaModelPaging : allUserModelPaging;

  const [userHasManuallyOverriddenLLM, setUserHasManuallyOverriddenLLM] =
    useState(false);
  const [chatSession, setChatSession] = useState<ChatSession | null>(null);
  // Manual override value — only used when userHasManuallyOverriddenLLM is true
  const [manualLlm, setManualLlm] = useState<LlmDescriptor>({
    name: "",
    provider: "",
    modelName: "",
  });

  const prevAgentIdRef = useRef<number | undefined>(undefined);

  useEffect(() => {
    if (
      activeAgent?.id !== undefined &&
      prevAgentIdRef.current !== undefined &&
      activeAgent.id !== prevAgentIdRef.current
    ) {
      setUserHasManuallyOverriddenLLM(false);
    }
    prevAgentIdRef.current = activeAgent?.id;
  }, [activeAgent?.id]);

  // A model that the user picks belongs to the chat where they picked it, as
  // the chat's actions do. A move to another chat or to a new session drops
  // the pick, and the new place shows its own model.
  // The picks that this tab saved, for each chat.
  const [savedPicks, setSavedPicks] = useState<Map<string, LlmDescriptor>>(
    () => new Map()
  );
  const modelSessionIdRef = useRef<string | undefined>(currentChatSession?.id);
  // The chat that a send made from a manual choice keeps that choice.
  const modelHandedOffSessionIdRef = useRef<string | null>(null);
  useEffect(() => {
    const nextId = currentChatSession?.id;
    if (nextId === modelSessionIdRef.current) return;
    modelSessionIdRef.current = nextId;
    if (nextId !== undefined && nextId === modelHandedOffSessionIdRef.current) {
      modelHandedOffSessionIdRef.current = null;
      return;
    }
    setUserHasManuallyOverriddenLLM(false);
    setManualLlm({ name: "", provider: "", modelName: "" });
  }, [currentChatSession?.id]);

  function getValidLlmDescriptor(
    modelName: string | null | undefined
  ): LlmDescriptor {
    return getValidLlmDescriptorForProviders(
      modelName,
      llmProviders,
      defaultText
    );
  }

  // Compute the resolved LLM synchronously so it's never one render behind.
  // A second memo preserves object identity when the resolved fields stay the
  // same, preventing unnecessary re-creation of downstream callbacks.
  const resolvedCurrentLlm = useMemo((): LlmDescriptor => {
    if (llmProviders === undefined || llmProviders === null) {
      return manualLlm;
    }

    // A choice made in this tab does not outlive the model: the admin can
    // turn the model off while the chat is open.
    if (
      userHasManuallyOverriddenLLM &&
      !isTurnedOffModel(manualLlm, llmProviders)
    ) {
      return manualLlm;
    }

    // The chat list holds the model that the chat had when the list loaded,
    // so a pick that this tab saved after that comes first.
    const savedPick =
      currentChatSession && savedPicks.get(currentChatSession.id);
    if (savedPick && !isTurnedOffModel(savedPick, llmProviders)) {
      return savedPick;
    }

    if (currentChatSession?.current_alternate_model) {
      return getValidLlmDescriptorForProviders(
        currentChatSession.current_alternate_model,
        llmProviders,
        defaultText
      );
    }

    if (activeAgent && activeAgent.id !== DEFAULT_AGENT_ID) {
      const agentOverride = getProviderOverrideForAgent(
        activeAgent,
        llmProviders
      );
      return (
        agentOverride ??
        getDefaultLlmDescriptor(llmProviders, defaultText) ??
        manualLlm
      );
    }

    if (user?.preferences?.default_model) {
      return getValidLlmDescriptorForProviders(
        user.preferences.default_model,
        llmProviders,
        defaultText
      );
    }

    return getDefaultLlmDescriptor(llmProviders, defaultText) ?? manualLlm;
  }, [
    llmProviders,
    defaultText,
    currentChatSession?.id,
    currentChatSession?.current_alternate_model,
    savedPicks,
    userHasManuallyOverriddenLLM,
    manualLlm.name,
    manualLlm.provider,
    manualLlm.modelName,
    manualLlm.modelConfigurationId,
    activeAgent?.id,
    activeAgent?.default_model_configuration_id,
    user?.preferences?.default_model,
  ]);
  const currentLlm = useMemo(
    () => resolvedCurrentLlm,
    [
      resolvedCurrentLlm.name,
      resolvedCurrentLlm.provider,
      resolvedCurrentLlm.modelName,
      // Normalized so undefined vs null cannot produce a fresh identity.
      resolvedCurrentLlm.modelConfigurationId ?? null,
    ]
  );

  // Keep chatSession state in sync (used by temperature effect)
  useEffect(() => {
    setChatSession(currentChatSession || null);
  }, [currentChatSession]);

  const [imageFilesPresent, setImageFilesPresent] = useState(false);

  const updateImageFilesPresent = (present: boolean) => {
    setImageFilesPresent(present);
  };

  // A pick in a chat that exists is saved at once, as a change to the chat's
  // actions is. A new chat has no row yet, so the send saves its pick.
  const updateCurrentLlm = (newLlm: LlmDescriptor) => {
    setManualLlm(newLlm);
    setUserHasManuallyOverriddenLLM(true);
    const sessionId = currentChatSession?.id;
    if (!sessionId) return;
    setSavedPicks((picks) => new Map(picks).set(sessionId, newLlm));
    void enqueueOverrideWrite(() =>
      updateLlmOverrideForChatSession(
        sessionId,
        structureValue(
          newLlm.name,
          newLlm.provider,
          newLlm.modelName,
          newLlm.modelConfigurationId
        )
      )
    );
  };

  const updateCurrentLlmToModelName = (modelName: string) => {
    updateCurrentLlm(getValidLlmDescriptor(modelName));
  };

  const updateModelOverrideBasedOnChatSession = (chatSession?: ChatSession) => {
    if (chatSession && chatSession.current_alternate_model?.length > 0) {
      setManualLlm(getValidLlmDescriptor(chatSession.current_alternate_model));
    }
  };

  const [temperature, setTemperature] = useState<number>(() => {
    if (currentChatSession?.current_temperature_override != null) {
      return currentChatSession.current_temperature_override;
    } else if (
      activeAgent?.tools.some((tool) => tool.in_code_tool_id === SEARCH_TOOL_ID)
    ) {
      return 0;
    }
    return 0.5;
  });

  const [reasoningEffort, setReasoningEffort] =
    useState<ReasoningEffortOverride | null>(
      currentChatSession?.current_reasoning_effort_override ?? null
    );
  const [temperatureExplicitlySet, setTemperatureExplicitlySet] =
    useState(false);

  // A selection bumps selectionGen alongside its value, and a confirmed
  // persist records the generation whose values it wrote. Overrides are
  // unconfirmed while persistedGen trails, so a selection made mid-persist
  // can never be marked clean by an older persist completing.
  const [selectionGen, setSelectionGen] = useState(0);
  const persistedGenRef = useRef(0);

  // Serializes every override PUT so an older selection can never land on
  // the server after a newer one. persistOverrides joins the same chain.
  const overrideWriteChainRef = useRef<Promise<unknown>>(Promise.resolve());
  const enqueueOverrideWrite = useCallback(
    (write: () => Promise<Response>): Promise<Response> => {
      const next = overrideWriteChainRef.current.then(write, write);
      overrideWriteChainRef.current = next.catch(() => undefined);
      return next;
    },
    []
  );

  // Session persisted while unbound. Its placeholder snapshot has no
  // overrides, so adopting it would wipe the selections just written to it.
  const handedOffSessionIdRef = useRef<string | null>(null);

  // Adopt the stored reasoning override (and reset the explicit-temperature
  // flag) only when session identity changes. Keying on identity, not the
  // object, keeps new-chat dep churn from wiping a pre-first-message choice.
  const prevSessionIdRef = useRef<string | null>(
    currentChatSession?.id ?? null
  );
  useEffect(() => {
    const sessionId = currentChatSession?.id ?? null;
    if (prevSessionIdRef.current === sessionId) return;
    prevSessionIdRef.current = sessionId;
    if (sessionId !== null && sessionId === handedOffSessionIdRef.current) {
      handedOffSessionIdRef.current = null;
      return;
    }
    setTemperatureExplicitlySet(false);
    persistedGenRef.current = selectionGen;
    setReasoningEffort(
      currentChatSession?.current_reasoning_effort_override ?? null
    );
  }, [currentChatSession]);

  const maxTemperature = useMemo(() => {
    // Check currentLlm first, fall back to chat session model if currentLlm isn't populated
    if (currentLlm.provider) {
      return isAnthropic(currentLlm.provider, currentLlm.modelName) ? 1.0 : 2.0;
    }
    const sessionModel = currentChatSession?.current_alternate_model
      ? parseLlmDescriptor(currentChatSession.current_alternate_model)
      : null;
    if (sessionModel?.provider) {
      return isAnthropic(sessionModel.provider, sessionModel.modelName)
        ? 1.0
        : 2.0;
    }
    return 2.0;
  }, [currentLlm, currentChatSession]);
  const boundedTemperature = Math.min(temperature, maxTemperature);

  // Mirrors the session's saved override into local state; opening a chat
  // never writes. A choice made before the session exists must survive until
  // persistOverrides writes it to the session the send creates. The send
  // calls persistOverrides before the new session binds, and the hand-off it
  // marks stops the identity reset above from discarding the choice.
  useEffect(() => {
    // A local slider choice outranks the snapshot, which may not reflect the
    // write yet. The flag is a dep so a session switch, which resets it,
    // re-runs this sync for the new session.
    if (temperatureExplicitlySet) return;

    if (currentChatSession?.current_temperature_override != null) {
      setTemperature(currentChatSession.current_temperature_override);
    } else if (
      activeAgent?.tools.some((tool) => tool.in_code_tool_id === SEARCH_TOOL_ID)
    ) {
      setTemperature(0);
    } else {
      setTemperature(0.5);
    }
  }, [
    activeAgent,
    currentChatSession,
    llmProviders,
    user?.preferences?.default_model,
    temperatureExplicitlySet,
  ]);

  const updateTemperature = (temperature: number) => {
    const boundedChoice = Math.min(temperature, maxTemperature);
    setTemperature(boundedChoice);
    setTemperatureExplicitlySet(true);
    setSelectionGen((generation) => generation + 1);
    const sessionId = chatSession?.id;
    if (sessionId) {
      void enqueueOverrideWrite(() =>
        updateTemperatureOverrideForChatSession(sessionId, boundedChoice)
      );
    }
  };

  const updateReasoningEffort = (effort: ReasoningEffortOverride | null) => {
    setReasoningEffort(effort);
    setSelectionGen((generation) => generation + 1);
    const sessionId = chatSession?.id;
    if (sessionId) {
      void enqueueOverrideWrite(() =>
        updateReasoningEffortForChatSession(sessionId, effort)
      );
    }
  };

  // persistOverrides is identity-stable, so it reads selections through this
  // ref instead of its closure.
  const latestSelection = {
    reasoningEffort,
    temperature: boundedTemperature,
    temperatureExplicitlySet,
    selectionGen,
    chatSessionId: chatSession?.id ?? null,
    modelChosen: userHasManuallyOverriddenLLM,
  };
  const latestSelectionRef = useRef(latestSelection);
  useLayoutEffect(() => {
    latestSelectionRef.current = latestSelection;
  });

  const persistOverrides = useCallback(
    async (sessionId: string): Promise<void> => {
      const selection = latestSelectionRef.current;
      if (selection.chatSessionId == null && selection.modelChosen)
        modelHandedOffSessionIdRef.current = sessionId;
      if (
        selection.chatSessionId != null &&
        persistedGenRef.current >= selection.selectionGen
      ) {
        return;
      }
      const writes: Promise<Response>[] = [];
      if (selection.reasoningEffort) {
        writes.push(
          enqueueOverrideWrite(() =>
            updateReasoningEffortForChatSession(
              sessionId,
              selection.reasoningEffort
            )
          )
        );
      }
      if (selection.temperatureExplicitlySet) {
        writes.push(
          enqueueOverrideWrite(() =>
            updateTemperatureOverrideForChatSession(
              sessionId,
              selection.temperature
            )
          )
        );
      }
      if (writes.length === 0) return;
      if (selection.chatSessionId == null) {
        handedOffSessionIdRef.current = sessionId;
      }
      const responses = await Promise.all(writes);
      const failed = responses.find((response) => !response.ok);
      if (failed) {
        throw new Error(
          `Failed to persist chat session overrides: ${failed.status}`
        );
      }
      persistedGenRef.current = Math.max(
        persistedGenRef.current,
        selection.selectionGen
      );
    },
    [enqueueOverrideWrite]
  );

  // Track if any provider exists for the current persona context.
  // Uses the persona-aware list so chat input reflects actual access,
  // falling back to the global list when no persona is selected.
  const hasAnyProvider = (llmProviders?.length ?? 0) > 0;

  return {
    updateModelOverrideBasedOnChatSession,
    currentLlm,
    updateCurrentLlm,
    temperature: boundedTemperature,
    updateTemperature,
    temperatureExplicitlySet,
    reasoningEffort,
    updateReasoningEffort,
    hasBoundSession: chatSession != null,
    persistOverrides,
    imageFilesPresent,
    updateImageFilesPresent,
    activeAgent: activeAgent ?? null,
    maxTemperature,
    hasTemperatureOverride:
      temperatureExplicitlySet ||
      currentChatSession?.current_temperature_override != null,
    llmProviders,
    modelPaging,
    isLoadingProviders:
      isLoadingAllProviders ||
      (personaId !== undefined && isLoadingPersonaProviders),
    hasAnyProvider,
  };
}

/**
 * Groups without member lists; read `member_count`. `enabled: false` skips the
 * request, e.g. below the plan groups need.
 */
export const useUserGroups = (
  enabled: boolean = true
): {
  data: UserGroup[] | undefined;
  isLoading: boolean;
  error: string;
  refreshUserGroups: () => void;
} => {
  const settings = useSettings();
  const isLoading = settings.isLoading;
  const isPaidEnterpriseFeaturesEnabled =
    enabled && !isLoading && settings.enterprise !== null;

  const url = userGroupListUrl({
    includeDefault: false,
    includeMembers: false,
  });
  const swrResponse = useSWR<UserGroup[]>(
    isPaidEnterpriseFeaturesEnabled ? url : null,
    errorHandlingFetcher
  );

  // Every variant, the same as useGroups' refreshGroups.
  const refreshUserGroups = () =>
    mutate(
      (key) =>
        typeof key === "string" && key.startsWith(SWR_KEYS.adminUserGroups)
    );

  if (isLoading) {
    return {
      data: undefined,
      isLoading: true,
      error: "",
      refreshUserGroups,
    };
  }

  if (!isPaidEnterpriseFeaturesEnabled) {
    return {
      data: [],
      isLoading: false,
      error: "",
      refreshUserGroups,
    };
  }

  return {
    ...swrResponse,
    refreshUserGroups,
  };
};

export const fetchConnectorIndexingStatus = async (
  request: IndexingStatusRequest = {},
  sourcePages: Record<ValidSources, number> | null = null
): Promise<ConnectorIndexingStatusLiteResponse[]> => {
  const response = await fetch(SWR_KEYS.indexingStatus, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      secondary_index: false,
      access_type_filters: [],
      last_status_filters: [],
      docs_count_operator: null,
      docs_count_value: null,
      source_to_page: sourcePages || {},
      ...request,
    }),
  });

  if (!response.ok) {
    throw new Error(`HTTP error! status: ${response.status}`);
  }

  return response.json();
};

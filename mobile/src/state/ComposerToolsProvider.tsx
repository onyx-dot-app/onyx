import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { useWorkspaceSettings } from "@/api/settings";
import { useAgentPluginIds } from "@/api/plugins";
import { useAvailableTools } from "@/api/tools";
import { useLlmProviders } from "@/api/chat/llm";
import type { ChatToolOptions } from "@/api/chat/stream";
import { DEFAULT_AGENT_ID, type MinimalAgent } from "@/chat/agents";
import { toLlmOverride, type ModelOption } from "@/chat/models";
import {
  buildInternalSearchFilters,
  configuredSources,
  type DocumentSource,
} from "@/chat/sources";
import {
  computeAllowedEntries,
  displayableTools,
  hasSearchToolsAvailable,
  isSearchTool,
  type ToolSnapshot,
} from "@/chat/tools";
import { useAgentPreferences } from "@/hooks/useAgentPreferences";
import { useConnectorSources } from "@/hooks/useConnectorSources";
import { useDeepResearchToggle } from "@/hooks/useDeepResearchToggle";
import { usePreferredTools } from "@/hooks/usePreferredTools";
import { useSelectedModel } from "@/hooks/useSelectedModel";
import { useSourceSelection } from "@/hooks/useSourceSelection";

const NO_TOOLS: ToolSnapshot[] = [];
const NO_IDS: number[] = [];
const NO_PLUGIN_IDS: string[] = [];
const NO_SOURCES: DocumentSource[] = [];

export interface ComposerTools {
  showDeepResearch: boolean;
  deepResearchEnabled: boolean;
  toggleDeepResearch: () => void;
  actionTools: ToolSnapshot[];
  unavailableToolIds: number[];
  preferredToolId: number | null;
  togglePreferredTool: (toolId: number) => void;
  disabledToolIds: number[];
  toggleToolEnabled: (toolId: number) => void;
  modelOptions: ModelOption[];
  effectiveModel: ModelOption | null;
  selectModel: (model: ModelOption) => void;
  sourceToolId: number | null;
  sourceOptions: DocumentSource[];
  enabledSourceCount: number;
  isSourceEnabled: (source: DocumentSource) => boolean;
  toggleSource: (source: DocumentSource) => void;
  enableAllSources: () => void;
  disableAllSources: () => void;
  notePendingSend: (agentForSend: MinimalAgent | null) => void;
  toolOptionsReady: boolean;
  toolOptionsFailed: boolean;
  retryToolOptions: () => void;
  resolveToolOptions: () => ChatToolOptions;
}

interface ComposerToolsInputs {
  chatSessionId: string | null;
  agent: MinimalAgent | null;
  isProjectWorkflow: boolean;
  projectId: number | null;
}

export function useComposerToolsState({
  chatSessionId,
  agent,
  isProjectWorkflow,
  projectId,
}: ComposerToolsInputs): ComposerTools {
  const { settings } = useWorkspaceSettings();
  const { tools: globallyAvailableTools, isSuccess: availableToolsLoaded } =
    useAvailableTools();
  const agentId = agent?.id;

  const { deepResearchEnabled, toggleDeepResearch: toggleResearchMode } =
    useDeepResearchToggle({
      chatSessionId,
      agentId,
    });
  const {
    preferredToolId,
    togglePreferredTool,
    preferTool,
    clearPreferredTool,
  } = usePreferredTools({
    chatSessionId,
    agentId,
    projectId,
  });
  useEffect(() => {
    if (preferredToolId !== null && deepResearchEnabled) toggleResearchMode();
  }, [preferredToolId, deepResearchEnabled, toggleResearchMode]);

  const toggleDeepResearch = useCallback(() => {
    if (!deepResearchEnabled) clearPreferredTool();
    toggleResearchMode();
  }, [deepResearchEnabled, clearPreferredTool, toggleResearchMode]);

  const {
    isLoaded: preferencesLoaded,
    loadFailed: preferencesFailed,
    reload: reloadPreferences,
    disabledToolIdsFor,
    disabledPluginIdsFor,
    setToolDisabled,
  } = useAgentPreferences();

  const pluginIdsByTool = useMemo(
    () =>
      new Map(
        globallyAvailableTools.map((tool) => [tool.id, tool.plugin_ids ?? []]),
      ),
    [globallyAvailableTools],
  );
  const toolPluginIds = useMemo(
    () => [...new Set([...pluginIdsByTool.values()].flat())],
    [pluginIdsByTool],
  );

  const [pendingSend, setPendingSend] = useState<{
    agent: MinimalAgent | null;
  } | null>(null);
  const [held, setHeld] = useState<{
    agent: MinimalAgent | null;
    sessionId: string | null;
  }>({ agent, sessionId: chatSessionId });
  if (
    agent &&
    (held.agent?.id !== agent.id || held.sessionId !== chatSessionId)
  ) {
    setHeld({ agent, sessionId: chatSessionId });
  } else if (
    !agent &&
    pendingSend &&
    held.sessionId === null &&
    chatSessionId !== null
  ) {
    setHeld({ agent: pendingSend.agent, sessionId: chatSessionId });
    setPendingSend(null);
  }
  const effectiveAgent =
    agent ?? (held.sessionId === chatSessionId ? held.agent : null);
  const effectiveAgentId = effectiveAgent?.id;
  const knownPluginIds =
    useAgentPluginIds(effectiveAgentId ?? null) ?? toolPluginIds;

  const canSearch = effectiveAgent
    ? hasSearchToolsAvailable(effectiveAgent.tools)
    : deepResearchEnabled;
  const showDeepResearch =
    !isProjectWorkflow && settings.deep_research_enabled && canSearch;

  const actionTools = useMemo(
    () => (effectiveAgent ? displayableTools(effectiveAgent.tools) : NO_TOOLS),
    [effectiveAgent],
  );

  const unavailableToolIds = useMemo(() => {
    if (!availableToolsLoaded) return NO_IDS;
    const availableIds = new Set(globallyAvailableTools.map((t) => t.id));
    return actionTools
      .filter((tool) => !availableIds.has(tool.id) && !isSearchTool(tool))
      .map((tool) => tool.id);
  }, [actionTools, availableToolsLoaded, globallyAvailableTools]);

  const disabledPluginIds = useMemo(
    () =>
      effectiveAgentId == null
        ? NO_PLUGIN_IDS
        : disabledPluginIdsFor(effectiveAgentId),
    [effectiveAgentId, disabledPluginIdsFor],
  );

  const disabledToolIds = useMemo(() => {
    if (effectiveAgentId == null || !effectiveAgent) return NO_IDS;
    const builtIn = disabledToolIdsFor(effectiveAgentId).filter(
      (toolId) => !pluginIdsByTool.get(toolId)?.length,
    );
    const offThroughPlugins = effectiveAgent.tools
      .filter((tool) => {
        const pluginIds = pluginIdsByTool.get(tool.id) ?? [];
        return (
          pluginIds.length > 0 &&
          pluginIds.every((id) => disabledPluginIds.includes(id))
        );
      })
      .map((tool) => tool.id);
    return [...builtIn, ...offThroughPlugins];
  }, [
    effectiveAgent,
    effectiveAgentId,
    disabledToolIdsFor,
    disabledPluginIds,
    pluginIdsByTool,
  ]);

  const { selectedModel, selectModel } = useSelectedModel({
    chatSessionId,
    agentId,
    projectId,
  });
  const { options: modelOptions, defaultOption: defaultModel } =
    useLlmProviders(effectiveAgentId ?? null, selectedModel?.modelVersion);
  const effectiveModel = selectedModel ?? defaultModel;

  const sourcesManaged = !isProjectWorkflow;

  const searchTool = useMemo(
    () => actionTools.find(isSearchTool) ?? null,
    [actionTools],
  );
  const sourceToolId = sourcesManaged ? (searchTool?.id ?? null) : null;

  const { sources: connectorSources } = useConnectorSources();

  const agentSourceScope = useMemo(() => {
    if (!effectiveAgent || !sourcesManaged) return NO_SOURCES;
    if (effectiveAgent.id === DEFAULT_AGENT_ID) return connectorSources;
    const declared = effectiveAgent.knowledge_sources ?? NO_SOURCES;
    if (declared.length === 0 && effectiveAgent.tools.some(isSearchTool)) {
      return connectorSources;
    }
    return declared;
  }, [connectorSources, effectiveAgent, sourcesManaged]);

  const sourceOptions = useMemo(
    () => configuredSources(agentSourceScope),
    [agentSourceScope],
  );

  const {
    selectedSources,
    initialized: sourcesInitialized,
    isSourceEnabled,
    toggleSource: toggleSourceSelection,
    setSources,
    enableAllSources: enableAllSourceSelection,
    disableAllSources: disableAllSourceSelection,
  } = useSourceSelection(sourceOptions);

  const enabledSourceCount = useMemo(
    () => sourceOptions.filter(isSourceEnabled).length,
    [isSourceEnabled, sourceOptions],
  );

  const applyToolDisabled = useCallback(
    (toolId: number, disabled: boolean): Promise<void> => {
      const currentAgentId = effectiveAgentId;
      if (currentAgentId == null) return Promise.resolve();
      const tool = effectiveAgent?.tools.find((t) => t.id === toolId);
      if (!availableToolsLoaded && !tool?.in_code_tool_id) {
        return Promise.resolve();
      }
      if (disabled && preferredToolId === toolId) clearPreferredTool();
      return setToolDisabled(
        currentAgentId,
        toolId,
        disabled,
        pluginIdsByTool.get(toolId) ?? [],
      );
    },
    [
      availableToolsLoaded,
      clearPreferredTool,
      effectiveAgent,
      effectiveAgentId,
      pluginIdsByTool,
      preferredToolId,
      setToolDisabled,
    ],
  );

  const preferenceWriteAgentId = useRef<number | null>(null);
  const adopted = useRef<string | null>(null);
  useEffect(() => {
    if (sourceToolId == null || !sourcesInitialized) return;
    if (effectiveAgentId == null) return;
    if (!preferencesLoaded) return;
    if (preferenceWriteAgentId.current === effectiveAgentId) return;

    const searchDisabled = disabledToolIds.includes(sourceToolId);
    const scope = `${effectiveAgentId}:${sourceOptions.join(",")}`;
    if (adopted.current !== scope) {
      adopted.current = scope;
      if (searchDisabled && enabledSourceCount > 0) {
        disableAllSourceSelection();
        return;
      }
    }

    const wanted = enabledSourceCount > 0;
    if (wanted === !searchDisabled) return;
    const writingAgentId = effectiveAgentId;
    preferenceWriteAgentId.current = writingAgentId;
    void applyToolDisabled(sourceToolId, !wanted).finally(() => {
      if (preferenceWriteAgentId.current === writingAgentId) {
        preferenceWriteAgentId.current = null;
      }
    });
  }, [
    applyToolDisabled,
    disableAllSourceSelection,
    disabledToolIds,
    effectiveAgentId,
    enabledSourceCount,
    preferencesLoaded,
    sourceOptions,
    sourcesInitialized,
    sourceToolId,
  ]);

  const sourcesBeforeSearchOff = useRef<DocumentSource[]>(NO_SOURCES);

  const toggleToolEnabled = useCallback(
    (toolId: number) => {
      const wasDisabled = disabledToolIds.includes(toolId);
      const write = applyToolDisabled(toolId, !wasDisabled);
      if (toolId !== sourceToolId) return;
      const writingAgentId = effectiveAgentId ?? null;
      preferenceWriteAgentId.current = writingAgentId;
      void write.finally(() => {
        if (preferenceWriteAgentId.current === writingAgentId) {
          preferenceWriteAgentId.current = null;
        }
      });
      if (wasDisabled) {
        const previous = sourcesBeforeSearchOff.current.filter((source) =>
          sourceOptions.includes(source),
        );
        if (previous.length > 0) setSources(previous);
        else enableAllSourceSelection();
        sourcesBeforeSearchOff.current = NO_SOURCES;
      } else {
        sourcesBeforeSearchOff.current = selectedSources;
        disableAllSourceSelection();
      }
    },
    [
      applyToolDisabled,
      disableAllSourceSelection,
      disabledToolIds,
      effectiveAgentId,
      enableAllSourceSelection,
      selectedSources,
      setSources,
      sourceOptions,
      sourceToolId,
    ],
  );

  const toggleSource = useCallback(
    (source: DocumentSource) => {
      const wasEnabled = isSourceEnabled(source);
      toggleSourceSelection(source);
      if (sourceToolId == null) return;
      if (!wasEnabled) {
        preferTool(sourceToolId);
      } else if (enabledSourceCount <= 1 && preferredToolId === sourceToolId) {
        clearPreferredTool();
      }
    },
    [
      clearPreferredTool,
      enabledSourceCount,
      preferTool,
      preferredToolId,
      isSourceEnabled,
      sourceToolId,
      toggleSourceSelection,
    ],
  );

  const enableAllSources = useCallback(() => {
    enableAllSourceSelection();
    if (sourceToolId != null) preferTool(sourceToolId);
  }, [enableAllSourceSelection, preferTool, sourceToolId]);

  const disableAllSources = useCallback(() => {
    disableAllSourceSelection();
    if (sourceToolId != null && preferredToolId === sourceToolId) {
      clearPreferredTool();
    }
  }, [
    clearPreferredTool,
    disableAllSourceSelection,
    preferredToolId,
    sourceToolId,
  ]);

  const notePendingSend = useCallback(
    (agentForSend: MinimalAgent | null) =>
      setPendingSend({ agent: agentForSend }),
    [],
  );

  return useMemo(
    () => ({
      showDeepResearch,
      deepResearchEnabled,
      toggleDeepResearch,
      actionTools,
      unavailableToolIds,
      preferredToolId,
      togglePreferredTool,
      disabledToolIds,
      toggleToolEnabled,
      modelOptions,
      effectiveModel,
      selectModel,
      sourceToolId,
      sourceOptions,
      enabledSourceCount,
      isSourceEnabled,
      toggleSource,
      enableAllSources,
      disableAllSources,
      notePendingSend,
      toolOptionsReady:
        preferencesLoaded &&
        (availableToolsLoaded ||
          (disabledToolIds.length === 0 && disabledPluginIds.length === 0)),
      toolOptionsFailed: preferencesFailed,
      retryToolOptions: reloadPreferences,
      resolveToolOptions: () => {
        const allowed = effectiveAgent
          ? computeAllowedEntries(
              effectiveAgent.tools,
              disabledToolIds,
              disabledPluginIds,
              knownPluginIds,
            )
          : null;
        const preferenceIsSendable =
          preferredToolId != null &&
          !unavailableToolIds.includes(preferredToolId) &&
          !disabledToolIds.includes(preferredToolId) &&
          (effectiveAgent?.tools.some((tool) => tool.id === preferredToolId) ??
            false);

        return {
          deepResearch: showDeepResearch && deepResearchEnabled,
          allowed,
          preferredToolId:
            preferenceIsSendable && !(showDeepResearch && deepResearchEnabled)
              ? preferredToolId
              : null,
          internalSearchFilters: buildInternalSearchFilters(
            sourceOptions.filter(isSourceEnabled),
          ),
          llmOverride: selectedModel ? toLlmOverride(selectedModel) : null,
        };
      },
    }),
    [
      effectiveAgent,
      showDeepResearch,
      deepResearchEnabled,
      toggleDeepResearch,
      actionTools,
      unavailableToolIds,
      preferredToolId,
      togglePreferredTool,
      disabledToolIds,
      disabledPluginIds,
      knownPluginIds,
      toggleToolEnabled,
      modelOptions,
      effectiveModel,
      selectedModel,
      selectModel,
      sourceToolId,
      sourceOptions,
      enabledSourceCount,
      isSourceEnabled,
      toggleSource,
      enableAllSources,
      disableAllSources,
      notePendingSend,
      availableToolsLoaded,
      preferencesLoaded,
      preferencesFailed,
      reloadPreferences,
    ],
  );
}

const ComposerToolsContext = createContext<ComposerTools | undefined>(
  undefined,
);

interface ComposerToolsProviderProps {
  value: ComposerTools;
  children: ReactNode;
}

export function ComposerToolsProvider({
  value,
  children,
}: ComposerToolsProviderProps) {
  return (
    <ComposerToolsContext.Provider value={value}>
      {children}
    </ComposerToolsContext.Provider>
  );
}

export function useComposerTools(): ComposerTools {
  const tools = useContext(ComposerToolsContext);
  if (!tools) {
    throw new Error(
      "useComposerTools must be used within a ComposerToolsProvider",
    );
  }
  return tools;
}

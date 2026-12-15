"use client";

import { useMemo, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import type { MinimalAgent } from "@/lib/agents/types";
import {
  useLlmManager,
  type LlmDescriptor,
  type LlmManager,
} from "@/lib/hooks";
import { useToolConfiguration } from "@/lib/tools/hooks";
import type { ChatSessionQueue } from "@/lib/chat/types";
import useMultiModelChat from "@/hooks/useMultiModelChat";
import MultiModelSelector from "@/sections/model-selector/MultiModelSelector";
import AppInputBar from "@/sections/input/AppInputBar";

const READ_ONLY_QUEUE: ChatSessionQueue = {
  enabled: false,
  messages: [],
  error: null,
  busy: false,
  needsResponseSelection: false,
  submit: async () => false,
  withdraw: async () => null,
  interrupt: async () => {},
};

function ignore() {}

/**
 * The chat's model among the viewer's, by its name or, as an answer saves it,
 * its label. Null for a model the viewer does not have: a looser match would
 * give the first model of the list.
 */
function chatModel(
  providers: LlmManager["llmProviders"],
  modelName: string | null
): LlmDescriptor | null {
  if (modelName === null) return null;
  for (const provider of providers ?? []) {
    const model = provider.model_configurations.find(
      (candidate) =>
        candidate.name === modelName || candidate.display_name === modelName
    );
    if (model)
      return {
        name: provider.name ?? provider.provider,
        provider: provider.provider,
        modelName: model.name,
      };
  }
  return null;
}

export interface ReadOnlyComposerProps {
  agent: MinimalAgent;
  /** The chat's model. Without one, or when the viewer has no such model,
   *  the agent's default shows. */
  modelName: string | null;
  /** Sits over the locked input bar, such as a way to a chat of one's own.
   *  Only its own controls take the pointer, so the bar's tooltip shows
   *  around them. */
  children?: ReactNode;
}

/**
 * The composer of a shared chat, which only its owner writes in: the open
 * chat's model row and input bar, locked, each saying why on hover. Its own
 * model and tool state are local, so the open chat's stay as they are.
 */
export default function ReadOnlyComposer({
  agent,
  modelName,
  children,
}: ReadOnlyComposerProps) {
  const t = useTranslations("chat.sharedChat");
  const agentLlmManager = useLlmManager(undefined, agent);
  const toolConfiguration = useToolConfiguration(agent.id);
  const llmManager = useMemo((): LlmManager => {
    const chatLlm = chatModel(agentLlmManager.llmProviders, modelName);
    return chatLlm
      ? { ...agentLlmManager, currentLlm: chatLlm }
      : agentLlmManager;
  }, [agentLlmManager, modelName]);
  const { selectedModels } = useMultiModelChat(llmManager);

  return (
    <>
      <div className="pb-1">
        <MultiModelSelector
          disabled
          disabledTooltip={t("modelSelector.locked.tooltip")}
          selectedModels={selectedModels}
          onAdd={ignore}
          onRemove={ignore}
          onReplace={ignore}
        />
      </div>
      <div className="relative w-full">
        <AppInputBar
          disabled
          lockedTooltip={t("inputBar.locked.tooltip")}
          persistDraft={false}
          chatState="input"
          activeAgent={agent}
          llmManager={llmManager}
          toolConfiguration={toolConfiguration}
          queue={READ_ONLY_QUEUE}
          onSubmit={ignore}
          stopGenerating={ignore}
          handleFileUpload={ignore}
        />
        {children && (
          <div className="absolute inset-0 pointer-events-none">{children}</div>
        )}
      </div>
    </>
  );
}

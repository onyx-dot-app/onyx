import type { SendMessageParams } from "@/app/app/services/lib";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import type { UseMultiModelChatReturn } from "@/hooks/useMultiModelChat";
import type { LlmManager } from "@/lib/hooks";
import { isFixtureId, isMockChatId } from "./fixtureIds";

// An empty allowlist disables tools. A null allowlist inherits the agent's tools.
export const MOCK_CHAT_OPTIONS = {
  origin: "webapp",
  toolOptions: { allowed: [], preferred: null, internal_search_filters: null },
} satisfies Pick<SendMessageParams, "origin" | "toolOptions">;

export function chatMode(
  chatId: string | null,
  projectId?: string | number | null,
  agentId?: string | number | null
) {
  if (process.env.NODE_ENV === "production") return "live";
  if ([chatId, projectId, agentId].some(isFixtureId)) return "example";
  return isMockChatId(chatId) ? "mock" : "live";
}

export function chatModeAt(params: URLSearchParams) {
  return chatMode(
    params.get(SEARCH_PARAM_NAMES.CHAT_ID),
    params.get(SEARCH_PARAM_NAMES.PROJECT_ID),
    params.get(SEARCH_PARAM_NAMES.AGENT_ID)
  );
}

// Navigation can leave a stale composer active while the next chat loads.
// Read the URL and store at the time of the action, including for uploads.
export function chatSendTarget(composer: string | null, store: string | null) {
  if (process.env.NODE_ENV === "production") return "live";
  const params = new URLSearchParams(window.location.search);
  const target = chatModeAt(params);
  if (target === "example" || isFixtureId(composer) || isFixtureId(store))
    return "blocked";
  if (target === "live")
    return [composer, store].some(isMockChatId) ? "blocked" : "live";
  const id = params.get(SEARCH_PARAM_NAMES.CHAT_ID);
  return composer === id && store === id ? "mock" : "blocked";
}

export function chatModels(
  mode: ReturnType<typeof chatMode>,
  llmManager: LlmManager,
  multiModel: UseMultiModelChatReturn
) {
  if (mode !== "mock") return { llmManager, multiModel };
  return {
    llmManager: {
      ...llmManager,
      hasAnyProvider: true,
      isLoadingProviders: false,
    },
    multiModel: {
      ...multiModel,
      isMultiModelActive: false,
      selectedModels: [],
    },
  };
}

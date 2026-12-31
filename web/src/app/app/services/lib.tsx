import type { ChromeContext } from "@onyx-ai/shared/api";
import { DocumentInfoPacket, StreamStopInfo } from "@/lib/search/types";
import type { ChatToolOptions } from "@/lib/tools/types";

import { mutate } from "swr";
import { handleSSEStream } from "@/lib/search/streamingUtils";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { ComposedMention, PendingChatMessage } from "@/lib/chat/types";
import { requestMentions } from "@/lib/chat/mentions";
import { ReasoningEffortOverride } from "@/lib/languageModels/types";
import { FeedbackType } from "@/app/app/types";
import {
  BackendMessage,
  ChatSessionNameInfo,
  DocumentsResponse,
  FileDescriptor,
  FileChatDisplay,
  Message,
  MessageResponseIDInfo,
  MultiModelMessageResponseIDInfo,
  RateLimitDetails,
  RATE_LIMITED_ERROR_CODE,
  APPROVAL_PENDING_ERROR_CODE,
  ResearchType,
  RetrievalType,
  StreamingError,
  ToolCallMetadata,
  UserKnowledgeFilePacket,
} from "@/app/app/types";
import { ONE_SHOT_SEARCH_PARAMS, SEARCH_PARAM_NAMES } from "./searchParams";
import { forgetChatPlaces } from "@/lib/sidebar/windowPlaces";
import { Packet, StreamCursor } from "@/app/app/services/streamingModels";
import { FetchError, type ErrorResponseBody } from "@/lib/fetcher";
import { isSessionEndedResponse } from "@/lib/auth/utils";
import { revalidateCurrentUser } from "@/lib/users/svc";

export async function updateLlmOverrideForChatSession(
  chatSessionId: string,
  newAlternateModel: string
) {
  const response = await fetch("/api/chat/update-chat-session-model", {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      chat_session_id: chatSessionId,
      new_alternate_model: newAlternateModel,
    }),
  });
  return response;
}

export async function updateTemperatureOverrideForChatSession(
  chatSessionId: string,
  newTemperature: number
) {
  const response = await fetch("/api/chat/update-chat-session-temperature", {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      chat_session_id: chatSessionId,
      temperature_override: newTemperature,
    }),
  });
  return response;
}

export async function updateReasoningEffortForChatSession(
  chatSessionId: string,
  newReasoningEffort: ReasoningEffortOverride | null
) {
  const response = await fetch("/api/chat/update-chat-session-reasoning", {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      chat_session_id: chatSessionId,
      reasoning_effort_override: newReasoningEffort,
    }),
  });
  return response;
}

// Mirrors backend `CreateChatSessionID`. Older servers omit `incognito`.
interface CreateChatSessionResponse {
  chat_session_id: string;
  incognito?: boolean;
}

export async function createChatSession(
  personaId: number,
  description: string | null,
  projectId: number | null,
  incognito: boolean = false,
  incognitoSessionId: string | null = null
): Promise<string> {
  const createChatSessionResponse = await fetch(
    "/api/chat/create-chat-session",
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        persona_id: personaId,
        description,
        project_id: projectId,
        incognito,
        incognito_session_id: incognitoSessionId,
      }),
    }
  );
  if (!createChatSessionResponse.ok) {
    const errorBody: ErrorResponseBody = await createChatSessionResponse
      .json()
      .catch(() => ({}));
    if (isSessionEndedResponse(createChatSessionResponse.status, errorBody)) {
      void revalidateCurrentUser();
    }
    console.error(
      `Failed to create chat session - ${createChatSessionResponse.status}`
    );
    throw Error("Failed to create chat session");
  }
  const chatSessionResponseJson: CreateChatSessionResponse =
    await createChatSessionResponse.json();
  // A server that omits the echo (e.g. an old pod mid-deploy) did not pin the
  // mode, so proceeding would silently persist a believed-incognito chat.
  if (incognito && chatSessionResponseJson.incognito !== true) {
    throw Error("Server did not honor the incognito request");
  }
  return chatSessionResponseJson.chat_session_id;
}

export async function endIncognitoSession(sessionId: string): Promise<boolean> {
  // The server finds the session's uploads itself, so nothing to send.
  const response = await fetch(`/api/chat/end-incognito-session/${sessionId}`, {
    method: "POST",
  });
  if (!response.ok) {
    console.error(`Failed to end incognito session - ${response.status}`);
  }
  return response.ok;
}

export type PacketType =
  | ToolCallMetadata
  | BackendMessage
  | DocumentInfoPacket
  | DocumentsResponse
  | FileChatDisplay
  | StreamingError
  | MessageResponseIDInfo
  | MultiModelMessageResponseIDInfo
  | ChatSessionNameInfo
  | StreamStopInfo
  | UserKnowledgeFilePacket
  | Packet;

// Origin of the message for telemetry tracking.
// Keep in sync with backend: backend/onyx/server/query_and_chat/models.py::MessageOrigin
export type MessageOrigin =
  | "webapp"
  | "chrome_extension"
  | "api"
  | "slackbot"
  | "unknown";

export interface LLMOverride {
  model_provider: string;
  model_version: string;
  temperature?: number;
  display_name?: string;
  model_configuration_id?: number | null;
}

export interface SendMessageParams {
  message: string;
  fileDescriptors?: FileDescriptor[];
  mentions?: ComposedMention[];
  parentMessageId: number | null;
  chatSessionId: string;
  // The tools, plugins and search filters of this request. A preferred tool
  // is a preference; invocation is not guaranteed.
  toolOptions: ChatToolOptions;
  signal?: AbortSignal;
  modelProvider?: string;
  modelVersion?: string;
  modelConfigurationId?: number | null;
  temperature?: number;
  llmOverrides?: LLMOverride[];
  origin?: MessageOrigin;
  // Additional context injected into the LLM call but not stored/shown in chat.
  // Used e.g. by Chrome extension "Read this tab" feature.
  additionalContext?: string;
  // The extension side panel's Chrome window and tab
  chromeContext?: ChromeContext | null;
  // The chat's "Your Chrome" switch, when the user flipped it
  browser?: "chrome" | "sandbox" | null;
}

export class ChatSendRejectedError extends Error {
  constructor(
    message: string,
    readonly errorCode?: string
  ) {
    super(message);
  }
}

/** The chat waits for a tool approval or answers; the server saved nothing. */
export class ApprovalPendingError extends ChatSendRejectedError {}

export async function* sendMessage({
  message,
  fileDescriptors,
  mentions,
  parentMessageId,
  chatSessionId,
  toolOptions,
  signal,
  modelProvider,
  modelVersion,
  modelConfigurationId,
  temperature,
  llmOverrides,
  origin,
  additionalContext,
  chromeContext,
  browser,
}: SendMessageParams): AsyncGenerator<PacketType, void, unknown> {
  const payload = {
    message: message,
    chat_session_id: chatSessionId,
    parent_message_id: parentMessageId,
    file_descriptors: fileDescriptors,
    mentions: requestMentions(mentions ?? []),
    tool_options: toolOptions,
    llm_override:
      temperature || modelVersion || modelConfigurationId != null
        ? {
            temperature,
            model_provider: modelProvider,
            model_version: modelVersion,
            model_configuration_id: modelConfigurationId ?? null,
          }
        : null,
    llm_overrides: llmOverrides ?? null,
    // Default to "unknown" for consistency with backend; callers should set explicitly
    origin: origin ?? "unknown",
    additional_context: additionalContext ?? null,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    chrome_context: chromeContext ?? null,
    browser: browser ?? null,
    accepts_follow_ups: true,
    accepts_chat_session_name: true,
  };

  const body = JSON.stringify(payload);

  const response = await fetch(`/api/chat/send-chat-message`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body,
    signal,
  });

  if (!response.ok) {
    const data: ErrorResponseBody & RateLimitDetails = await response
      .json()
      .catch(() => ({}));

    // Surface the usage rate-limit (429) as a structured StreamingError packet
    // so the chat UI can render the dedicated usage-limit banner. Throwing a
    // bare Error here would flatten error_code/reset_at into an opaque string.
    if (
      response.status === 429 &&
      data.error_code === RATE_LIMITED_ERROR_CODE
    ) {
      const rateLimitDetails: RateLimitDetails = {
        scope: data.scope,
        reset_at: data.reset_at,
        retry_after_seconds: data.retry_after_seconds,
        model: data.model,
        shared_model_budget: data.shared_model_budget,
        limit_type: data.limit_type,
        policy: data.policy,
      };
      const streamingError: StreamingError = {
        error: data.detail ?? "You've reached your usage limit.",
        stack_trace: "",
        error_code: RATE_LIMITED_ERROR_CODE,
        // Regenerate would just re-trip the limit, so this is not retryable.
        is_retryable: false,
        details: rateLimitDetails,
      };
      yield streamingError;
      return;
    }

    if (isSessionEndedResponse(response.status, data)) {
      void revalidateCurrentUser();
    }

    const message = data.detail ?? `HTTP error! status: ${response.status}`;
    if (data.error_code === APPROVAL_PENDING_ERROR_CODE) {
      throw new ApprovalPendingError(message);
    }
    if (response.status < 500 && response.status !== 408) {
      throw new ChatSendRejectedError(message, data.error_code);
    }
    throw new Error(message);
  }

  yield* withoutHeartbeats(
    readChatStream<PacketType>(chatSessionId, response, signal)
  );
}

// Both readers of a turn pass through here, so either one removes the pending
// input a turn accepts.
async function* readChatStream<T extends PacketType | StreamCursor>(
  chatSessionId: string,
  response: Response,
  signal?: AbortSignal
): AsyncGenerator<T, void, unknown> {
  for await (const packet of handleSSEStream<T>(response, signal)) {
    if ("obj" in packet && packet.obj.type === "user_message") {
      const { id } = packet.obj;
      void mutate<PendingChatMessage[]>(
        SWR_KEYS.pendingChatMessages(chatSessionId),
        (current) => current?.filter((message) => message.id !== id),
        { revalidate: false }
      );
    }
    yield packet;
  }
}

// Drops keepalive heartbeats so stream consumers only ever see run state.
async function* withoutHeartbeats(
  stream: AsyncGenerator<PacketType, void, unknown>
): AsyncGenerator<PacketType, void, unknown> {
  for await (const packet of stream) {
    if ("obj" in packet && packet.obj.type === "chat_heartbeat") {
      continue;
    }
    yield packet;
  }
}

// Cursors apply only to the named stream and its retained packet prefix.
// A shared reader reads a public chat through its share link.
export async function* resumeStream(
  chatSessionId: string,
  streamId: number,
  cursor: number,
  signal?: AbortSignal,
  { shared = false }: { shared?: boolean } = {}
): AsyncGenerator<PacketType | StreamCursor, void, unknown> {
  const response = await fetch(
    `/api/chat/chat-session/${chatSessionId}/resume-stream?stream_id=${streamId}&cursor=${cursor}${shared ? "&is_shared=True" : ""}`,
    { signal }
  );

  if (!response.ok) {
    const data: ErrorResponseBody = await response.json().catch(() => ({}));
    throw new FetchError(
      data.detail ?? `HTTP error! status: ${response.status}`,
      response.status,
      data
    );
  }

  yield* readChatStream<PacketType | StreamCursor>(
    chatSessionId,
    response,
    signal
  );
}

export async function setPreferredResponse(
  userMessageId: number,
  preferredResponseId: number
): Promise<Response> {
  return fetch("/api/chat/set-preferred-response", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      user_message_id: userMessageId,
      preferred_response_id: preferredResponseId,
    }),
  });
}

export async function nameChatSession(chatSessionId: string) {
  const response = await fetch("/api/chat/rename-chat-session", {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      chat_session_id: chatSessionId,
      name: null,
    }),
  });
  return response;
}

export async function patchMessageToBeLatest(messageId: number) {
  const response = await fetch("/api/chat/set-message-as-latest", {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      message_id: messageId,
    }),
  });
  return response;
}

export async function handleChatFeedback(
  messageId: number,
  feedback: FeedbackType,
  feedbackDetails: string,
  predefinedFeedback: string | undefined
) {
  const response = await fetch("/api/chat/create-chat-message-feedback", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      chat_message_id: messageId,
      is_positive: feedback === "like",
      feedback_text: feedbackDetails,
      predefined_feedback: predefinedFeedback,
    }),
  });
  return response;
}

export async function removeChatFeedback(messageId: number) {
  const response = await fetch(
    `/api/chat/remove-chat-message-feedback?chat_message_id=${messageId}`,
    {
      method: "DELETE",
      headers: {
        "Content-Type": "application/json",
      },
    }
  );
  return response;
}

/** A `null` name asks the server to generate one; `regenerate` replaces a
 * saved name too. */
export async function renameChatSession(
  chatSessionId: string,
  newName: string | null,
  regenerate = false
) {
  const response = await fetch(`/api/chat/rename-chat-session`, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      chat_session_id: chatSessionId,
      name: newName,
      regenerate,
    }),
  });
  return response;
}

/** Throws when the server does not delete the session. */
export async function deleteChatSession(chatSessionId: string): Promise<void> {
  const response = await fetch(
    `/api/chat/delete-chat-session/${chatSessionId}`,
    {
      method: "DELETE",
    }
  );
  if (!response.ok) {
    throw new Error(`Failed to delete chat session: ${response.status}`);
  }
  forgetChatPlaces(chatSessionId);
}

/** Pins the chat to the user's sidebar, or removes the pin. Throws when the
 * server refuses. */
export async function setChatSessionPinned(
  chatSessionId: string,
  pinned: boolean
): Promise<void> {
  const response = await fetch(`/api/chat/chat-session/${chatSessionId}/pin`, {
    method: pinned ? "PUT" : "DELETE",
  });
  if (!response.ok) {
    throw new Error(`Failed to change the pin: ${response.status}`);
  }
}

export async function deleteAllChatSessions() {
  const response = await fetch(`/api/chat/delete-all-chat-sessions`, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
    },
  });
  if (response.ok) forgetChatPlaces();
  return response;
}

export function processRawChatHistory(
  rawMessages: BackendMessage[],
  packets: Packet[][]
): Map<number, Message> {
  const messages: Map<number, Message> = new Map();
  const parentMessageChildrenMap: Map<number, number[]> = new Map();

  let agentMessageInd = 0;

  rawMessages.forEach((messageInfo, _ind) => {
    const packetsForMessage = packets[agentMessageInd];
    if (messageInfo.message_type === "assistant") {
      agentMessageInd++;
    }

    const hasContextDocs = (messageInfo?.context_docs || []).length > 0;
    let retrievalType;
    if (hasContextDocs) {
      if (messageInfo.rephrased_query) {
        retrievalType = RetrievalType.Search;
      } else {
        retrievalType = RetrievalType.SelectedDocs;
      }
    } else {
      retrievalType = RetrievalType.None;
    }

    const message: Message = {
      nodeId: messageInfo.message_id,
      messageId: messageInfo.message_id,
      responseStatus: messageInfo.response_status,
      message: messageInfo.message,
      errorMessage: messageInfo.error_info?.error ?? messageInfo.error,
      errorCode: messageInfo.error_info?.error_code,
      isRetryable: messageInfo.error_info?.is_retryable,
      errorDetails: messageInfo.error_info?.details,
      type:
        messageInfo.error_info || messageInfo.error
          ? "error"
          : (messageInfo.message_type as Message["type"]),
      files: messageInfo.files,
      mentions: messageInfo.mentions,
      alternateAgentID:
        messageInfo.alternate_assistant_id !== null
          ? Number(messageInfo.alternate_assistant_id)
          : null,
      toolCall: messageInfo.tool_call,
      parentNodeId: messageInfo.parent_message,
      childrenNodeIds: [],
      latestChildNodeId: messageInfo.latest_child_message,
      overridden_model: messageInfo.overridden_model,
      packets: packetsForMessage || [],
      restoredPacketCount:
        messageInfo.message_type === "assistant"
          ? packetsForMessage?.length
          : undefined,
      currentFeedback: messageInfo.current_feedback as FeedbackType | null,
      timeSent: messageInfo.time_sent,
      preferredResponseId: messageInfo.preferred_response_id ?? null,
      modelDisplayName: messageInfo.model_display_name ?? null,
      agent:
        messageInfo.persona_id != null && messageInfo.persona_name != null
          ? {
              id: messageInfo.persona_id,
              name: messageInfo.persona_name,
              icon_name: messageInfo.persona_icon_name ?? undefined,
              uploaded_image_id:
                messageInfo.persona_uploaded_image_id ?? undefined,
            }
          : null,
      isMultiModelResponse: messageInfo.is_multi_model_response,
    };

    // Only agent messages carry these fields, so that a reloaded message is
    // identical to what is computed at streaming time.
    if (messageInfo.message_type === "assistant") {
      message.retrievalType = retrievalType;
      message.researchType = messageInfo.research_type as
        | ResearchType
        | undefined;
      message.query = messageInfo.rephrased_query;
      message.documents = messageInfo?.context_docs || [];
      message.citations = messageInfo?.citations || {};
      message.processingDurationSeconds =
        messageInfo.processing_duration_seconds;
      message.contextCompacted = messageInfo.context_compacted ?? false;
    }

    messages.set(messageInfo.message_id, message);

    if (messageInfo.parent_message !== null) {
      if (!parentMessageChildrenMap.has(messageInfo.parent_message)) {
        parentMessageChildrenMap.set(messageInfo.parent_message, []);
      }
      parentMessageChildrenMap
        .get(messageInfo.parent_message)!
        .push(messageInfo.message_id);
    }
  });

  parentMessageChildrenMap.forEach((childrenIds, parentId) => {
    childrenIds.sort((a, b) => a - b);
    const parentMesage = messages.get(parentId);
    if (parentMesage) {
      parentMesage.childrenNodeIds = childrenIds;
    }
  });

  return messages;
}

const PARAMS_TO_SKIP = [
  ...ONE_SHOT_SEARCH_PARAMS,
  // only use these if explicitly passed in
  SEARCH_PARAM_NAMES.CHAT_ID,
  SEARCH_PARAM_NAMES.AGENT_ID,
  SEARCH_PARAM_NAMES.PROJECT_ID,
  // do not persist project context in the URL after navigation
  "projectid",
];

export function buildChatUrl(
  existingSearchParams: URLSearchParams | null,
  chatSessionId: string | null,
  personaId: number | null,
  search?: boolean
) {
  const finalSearchParams: string[] = [];
  if (chatSessionId) {
    finalSearchParams.push(
      `${
        search ? SEARCH_PARAM_NAMES.SEARCH_ID : SEARCH_PARAM_NAMES.CHAT_ID
      }=${chatSessionId}`
    );
  }
  if (personaId !== null) {
    finalSearchParams.push(`${SEARCH_PARAM_NAMES.AGENT_ID}=${personaId}`);
  }

  existingSearchParams?.forEach((value, key) => {
    if (!PARAMS_TO_SKIP.includes(key)) {
      finalSearchParams.push(`${key}=${value}`);
    }
  });

  const finalSearchParamsString = finalSearchParams.join("&");

  if (finalSearchParamsString) {
    return `/${search ? "search" : "app"}?${finalSearchParamsString}`;
  }

  return `/${search ? "search" : "app"}`;
}

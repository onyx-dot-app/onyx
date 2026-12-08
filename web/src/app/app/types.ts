import {
  OnyxDocument,
  SearchOnyxDocument,
  StreamStopReason,
} from "@/lib/search/types";
import { Packet, type PublishedFile } from "./services/streamingModels";
import { ReasoningEffortOverride } from "@/lib/languageModels/types";
import type { ChatToolOptions } from "@/lib/tools/types";
import type {
  ComposedMention,
  RecordedMention,
  RunStatus,
} from "@/lib/chat/types";

export type FeedbackType = "like" | "dislike";

export interface QueuedMessage {
  id: number;
  text: string;
}

/**
 * Maximum number of messages that can be queued while a response streams.
 */
export const MAX_QUEUED_MESSAGES = 5;

/** Stable empty reference for selectors/props; `readonly` guards the singleton. */
export const EMPTY_QUEUED_MESSAGES: readonly QueuedMessage[] = [];

export type ChatState =
  | "input"
  | "loading"
  | "streaming"
  | "cancelling"
  | "unconfirmed"
  | "toolBuilding"
  | "uploading";
export interface RegenerationState {
  regenerating: boolean;
  finalMessageIndex: number;
}

export enum RetrievalType {
  None = "none",
  Search = "search",
  SelectedDocs = "selectedDocs",
}

export enum ResearchType {
  LegacyAgentic = "LEGACY_AGENTIC",
  Thoughtful = "THOUGHTFUL",
  Deep = "DEEP",
  Fast = "FAST",
}

export enum ChatSessionSharedStatus {
  Private = "private",
  Public = "public",
}

export interface ChatSessionSummary {
  id: string;
  name: string | null;
  persona_id: number | null;
  time_created: string;
  shared_status: ChatSessionSharedStatus;
  current_alternate_model: string | null;
  current_temperature_override: number | null;
  current_reasoning_effort_override: ReasoningEffortOverride | null;
  highlights?: string[];
}

export interface ChatSessionGroup {
  title: string;
  chats: ChatSessionSummary[];
}

export interface ChatSearchResponse {
  groups: ChatSessionGroup[];
  has_more: boolean;
  next_page: number | null;
}

// The number of messages to buffer on the client side.
export const BUFFER_COUNT = 35;

// Citation number -> Document ID (allows O(1) lookup when rendering citations)
export type CitationMap = { [citation_num: number]: string };

export enum ChatFileType {
  IMAGE = "image",
  DOCUMENT = "document",
  PLAIN_TEXT = "plain_text",
  TABULAR = "tabular",
  USER_KNOWLEDGE = "user_knowledge",
}

export const isTextFile = (fileType: ChatFileType) =>
  [
    ChatFileType.PLAIN_TEXT,
    ChatFileType.TABULAR,
    ChatFileType.USER_KNOWLEDGE,
    ChatFileType.DOCUMENT,
  ].includes(fileType);

export interface FileDescriptor {
  id: string;
  type: ChatFileType;
  name?: string | null;

  user_file_id?: string | null;
  // FE only
  isUploading?: boolean;
}

export interface FileDescriptorWithHighlights extends FileDescriptor {
  match_highlights: string[];
}

export interface LLMRelevanceFilterPacket {
  relevant_chunk_indices: number[];
}

export interface ToolCallMetadata {
  tool_name: string;
  tool_args: Record<string, any>;
  tool_result?: Record<string, any>;
}

export interface ToolCallFinalResult {
  tool_name: string;
  tool_args: Record<string, any>;
  tool_result: Record<string, any>;
}

export interface ChatSession {
  id: string;
  name: string;
  persona_id: number;
  time_created: string;
  time_updated: string;
  shared_status: ChatSessionSharedStatus;
  project_id: number | null;
  current_alternate_model: string;
  current_temperature_override: number | null;
  current_reasoning_effort_override: ReasoningEffortOverride | null;
}

export interface SearchSession {
  search_session_id: string;
  documents: SearchOnyxDocument[];
  messages: BackendMessage[];
  description: string;
}

export interface Message {
  // Null means no saved SDK outcome; absent means an older API.
  responseStatus?: RunStatus | null;
  is_generating?: boolean;
  messageId?: number;
  nodeId: number; // Unique identifier for tree structure (can be negative for temp messages)
  message: string;
  // agent_results is the hidden question node of an automatic follow-up response.
  type: "user" | "assistant" | "agent_results" | "system" | "error"; // TODO: rename "assistant" to "agent" — https://linear.app/onyx-app/issue/ENG-3766
  retrievalType?: RetrievalType;
  researchType?: ResearchType;
  query?: string | null;
  files: FileDescriptor[];
  // What the user tagged in a question, one per tile until the server's
  // recorded mentions replace them.
  mentions?: ComposedMention[];
  toolCall: ToolCallMetadata | null;
  // for rebuilding the message tree - these now use nodeId
  parentNodeId: number | null;
  childrenNodeIds?: number[];
  latestChildNodeId?: number | null;
  alternateAgentID?: number | null;
  stackTrace?: string | null;
  errorMessage?: string | null;
  errorCode?: string | null;
  isRetryable?: boolean;
  errorDetails?: Record<string, any> | null;
  overridden_model?: string;
  stopReason?: StreamStopReason | null;

  // Multi-model answer generation
  preferredResponseId?: number | null;
  modelDisplayName?: string | null;
  /** One answer of a multi-model turn. A regeneration is never one. */
  isMultiModelResponse?: boolean;

  // new gen
  packets: Packet[];
  packetCount?: number; // Tracks packet count for React memo comparison (avoids reading from mutated array)

  // The replay position in the stream that writes this row. Retained only
  // with the packet prefix it covers; never persisted alone.
  replay?: { streamId: number; cursor: number };
  /** This client lost the response's stream; the server may still run it. */
  streamLost?: boolean;
  restoredPacketCount?: number;

  // cached values for easy access
  documents?: OnyxDocument[] | null;
  citations?: CitationMap;

  // feedback state
  currentFeedback?: FeedbackType | null;

  // Duration in seconds for processing this message (agent messages only)
  processingDurationSeconds?: number;

  // ISO timestamp; set by the client until the saved message loads.
  timeSent?: string;
}

/** A live stream and the response rows it writes. A multi-model turn lists
 * its answers in model-index order. The stream ID is not a message ID. */
export interface ChatStream {
  stream_id: number;
  response_ids: number[];
}

export interface BackendChatSession {
  chat_session_id: string;
  description: string;
  persona_id: number;
  persona_name: string;
  messages: BackendMessage[];
  time_created: string;
  time_updated: string;
  shared_status: ChatSessionSharedStatus;
  current_temperature_override: number | null;
  current_reasoning_effort_override: ReasoningEffortOverride | null;
  current_alternate_model?: string;

  owner_name: string | null;
  packets: Packet[][];
  // Set while a run is in flight and resumable via the resume-stream endpoint
  current_stream?: ChatStream | null;
  is_processing?: boolean;
  // True for sessions pinned to an incognito record mode.
  incognito?: boolean;
  // Set on a paged load when the current branch has messages before the page.
  has_older_messages?: boolean;
  // The files published in the chat, also by its subagents: the newest
  // version of each artifact, by the artifact's first publish. Set on a
  // latest-page load and on a shared chat's load.
  published_files?: PublishedFile[] | null;
  // The owner's saved tools and search filters; null means the agent's tools.
  tool_options?: ChatToolOptions | null;
  // The status route's `approvals_version` for the requests this load shows.
  approvals_version?: string;
}

export function toChatSession(backend: BackendChatSession): ChatSession {
  return {
    id: backend.chat_session_id,
    name: backend.description,
    persona_id: backend.persona_id,
    time_created: backend.time_created,
    time_updated: backend.time_updated,
    shared_status: backend.shared_status,
    project_id: null,
    current_alternate_model: backend.current_alternate_model ?? "",
    current_temperature_override: backend.current_temperature_override,
    current_reasoning_effort_override:
      backend.current_reasoning_effort_override,
  };
}

export interface BackendMessage {
  response_status?: Message["responseStatus"];
  message_id: number;
  message_type: string;
  research_type: string | null;
  parent_message: number | null;
  latest_child_message: number | null;
  message: string;
  rephrased_query: string | null;
  // Backend sends context_docs as a flat array of documents
  context_docs: OnyxDocument[] | null;
  time_sent: string;
  overridden_model: string;
  alternate_assistant_id: number | null; // TODO: rename to agent — https://linear.app/onyx-app/issue/ENG-3766
  chat_session_id: string;
  citations: CitationMap | null;
  files: FileDescriptor[];
  // Absent from older servers.
  mentions?: RecordedMention[];
  tool_call: ToolCallFinalResult | null;
  current_feedback: string | null;
  // Duration in seconds for processing this message (agent messages only)
  processing_duration_seconds?: number;

  sub_questions: SubQuestionDetail[];
  // Keeping existing properties
  comments: any;
  parentMessageId: number | null;
  refined_answer_improvement: boolean | null;
  is_agentic: boolean | null;
  // Multi-model answer generation
  preferred_response_id: number | null;
  model_display_name: string | null;
  is_multi_model_response: boolean;
  // Non-null when the model errored during generation
  error: string | null;
  error_info?: StreamingError | null;
}

export interface MessageResponseIDInfo {
  user_message_id: number | null;
  reserved_assistant_message_id: number; // TODO: rename to agent — https://linear.app/onyx-app/issue/ENG-3766
  // Absent from older servers.
  mentions?: RecordedMention[];
}

/** The name the server gave a new chat, sent on the turn's stream once saved. */
export interface ChatSessionNameInfo {
  chat_session_id: string;
  chat_session_name: string;
}

export interface ModelResponseSlot {
  message_id: number;
  model_name: string;
}

export interface MultiModelMessageResponseIDInfo {
  user_message_id: number | null;
  responses: ModelResponseSlot[];
  mentions?: RecordedMention[];
}

export interface UserKnowledgeFilePacket {
  user_files: FileDescriptor[];
}

export interface DocumentsResponse {
  top_documents: OnyxDocument[];
  rephrased_query: string | null;
  level?: number | null;
  level_question_num?: number | null;
}

export interface FileChatDisplay {
  file_ids: string[];
}

export interface StreamingError {
  error: string;
  stack_trace: string;
  error_code?: string;
  is_retryable?: boolean;
  details?: Record<string, any>;
}

// error_code emitted by the backend usage rate-limiter (429). Branch on this to
// show the dedicated usage-limit banner instead of the generic chat error.
export const RATE_LIMITED_ERROR_CODE = "RATE_LIMITED";
// The chat waits for an approval or answers, so it cannot start a new turn.
export const APPROVAL_PENDING_ERROR_CODE = "APPROVAL_PENDING";

// Shape of StreamingError.details for a RATE_LIMITED error — mirrors the 429
// JSON body so the banner can compute a human-friendly reset time.
export interface RateLimitDetails {
  scope?: string;
  reset_at?: string; // ISO timestamp
  retry_after_seconds?: number;
  // Set when the budget that ran out limits one model; other models still run.
  model?: string;
  // Which limit refused (such as llm_cost_cents) and whose plan it is in. A
  // tenant usage limit sends them; a token budget does not.
  limit_type?: string;
  policy?: string;
}

// The plan whose refusals say so and link to sales.
export const PLAYGROUND_LIMIT_POLICY = "playground";

export interface InputPrompt {
  id: number;
  prompt: string;
  content: string;
  active: boolean;
  is_public: boolean;
}

export interface EditPromptModalProps {
  onClose: () => void;

  promptId: number;
  editInputPrompt: (
    promptId: number,
    values: CreateInputPromptRequest
  ) => Promise<void>;
}
export interface CreateInputPromptRequest {
  prompt: string;
  content: string;
}

export interface AddPromptModalProps {
  onClose: () => void;
  onSubmit: (promptData: CreateInputPromptRequest) => void;
}
/**
 * // Start of Selection
 */

export interface BaseQuestionIdentifier {
  level: number;
  level_question_num: number;
}

export interface SubQuestionDetail extends BaseQuestionIdentifier {
  question: string;
  answer: string;
  sub_queries?: SubQueryDetail[] | null;
  context_docs?: { top_documents: OnyxDocument[] } | null;
  is_complete?: boolean;
  is_stopped?: boolean;
  answer_streaming?: boolean;
}

export interface SubQueryDetail {
  query: string;
  query_id: number;
  doc_ids?: number[] | null;
}

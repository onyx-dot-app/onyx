import { OnyxDocument } from "@/lib/search/types";
import type { RecordedMention } from "@/lib/chat/types";
import type {
  ElicitationPrompt,
  ToolQuestionAnswer,
  ToolQuestionInput,
} from "@onyx-ai/shared/api";

// Base interface for all streaming objects
interface BaseObj {
  type: string;
}

export enum PacketType {
  USER_MESSAGE = "user_message",
  INTEGRATION_CONNECTED = "integration_connected",
  MESSAGE_START = "message_start",
  MESSAGE_DELTA = "message_delta",
  MESSAGE_END = "message_end",

  STOP = "stop",
  SECTION_END = "section_end",
  ERROR = "error",

  // Specific tool packets
  SEARCH_TOOL_START = "search_tool_start",
  SEARCH_TOOL_QUERIES_DELTA = "search_tool_queries_delta",
  SEARCH_TOOL_FILTER_DELTA = "search_tool_filter_delta",
  SEARCH_TOOL_DOCUMENTS_DELTA = "search_tool_documents_delta",
  IMAGE_GENERATION_TOOL_START = "image_generation_start",
  IMAGE_GENERATION_TOOL_DELTA = "image_generation_final",
  PYTHON_TOOL_START = "python_tool_start",
  PYTHON_TOOL_DELTA = "python_tool_delta",
  FETCH_TOOL_START = "open_url_start",
  FETCH_TOOL_URLS = "open_url_urls",
  FETCH_TOOL_DOCUMENTS = "open_url_documents",

  // Tool call argument delta (streams tool args before tool executes)
  TOOL_CALL_ARGUMENT_DELTA = "tool_call_argument_delta",
  TOOL_CALL_DEBUG = "tool_call_debug",

  // Custom tool packets
  CUSTOM_TOOL_START = "custom_tool_start",
  CUSTOM_TOOL_ARGS = "custom_tool_args",
  CUSTOM_TOOL_DELTA = "custom_tool_delta",

  // File reader tool packets
  FILE_READER_START = "file_reader_start",
  FILE_READER_RESULT = "file_reader_result",
  // Memory tool packets
  MEMORY_TOOL_START = "memory_tool_start",
  MEMORY_TOOL_DELTA = "memory_tool_delta",
  MEMORY_TOOL_NO_ACCESS = "memory_tool_no_access",
  POSTGRES_TOOL_START = "postgres_tool_start",
  POSTGRES_TOOL_DOCUMENTS = "postgres_tool_documents",

  // Visuals: the guide step and one visual. The visual's arguments stream
  // first as tool call argument deltas.
  WIDGET_GUIDE_START = "widget_guide_start",
  SHOW_WIDGET_START = "show_widget_start",

  // Reasoning packets
  REASONING_START = "reasoning_start",
  REASONING_DELTA = "reasoning_delta",
  REASONING_DONE = "reasoning_done",

  // Citation packets
  CITATION_START = "citation_start",
  CITATION_END = "citation_end",
  // Backend sends individual citation_info packets during streaming
  CITATION_INFO = "citation_info",

  // Deep Research packets
  DEEP_RESEARCH_PLAN_START = "deep_research_plan_start",
  DEEP_RESEARCH_PLAN_DELTA = "deep_research_plan_delta",
  RESEARCH_AGENT_START = "research_agent_start",
  INTERMEDIATE_REPORT_START = "intermediate_report_start",
  INTERMEDIATE_REPORT_DELTA = "intermediate_report_delta",
  INTERMEDIATE_REPORT_CITED_DOCS = "intermediate_report_cited_docs",

  // Sandbox tool packets: exec_command and write_stdin share the output and
  // end packets
  EXEC_COMMAND_START = "exec_command_start",
  WRITE_STDIN_START = "write_stdin_start",
  EXEC_OUTPUT_DELTA = "exec_output_delta",
  EXEC_END = "exec_end",
  FILE_TOOL_PROGRESS = "file_tool_progress",
  APPLY_PATCH_START = "apply_patch_start",
  APPLY_PATCH_END = "apply_patch_end",
  PUBLISH_FILES_START = "publish_files_start",
  PUBLISH_FILES_END = "publish_files_end",

  // Code mode packets: one program that calls other tools. The nested calls
  // stream their own tool packets at the same placement with sub_turn_index.
  CODE_MODE_START = "code_mode_start",
  CODE_MODE_DELTA = "code_mode_delta",

  // Tool call approvals: the run waits for the user's decision on a request
  TOOL_APPROVAL_REQUEST = "tool_approval_request",
  TOOL_APPROVAL_RESOLVED = "tool_approval_resolved",

  // Questions: the run waits for the user's answers to a question call
  TOOL_QUESTION_REQUEST = "tool_question_request",
  TOOL_QUESTION_RESOLVED = "tool_question_resolved",
}

// Tool types of the removed Python tool, which saved chats still hold.
export const CODE_INTERPRETER_TOOL_TYPES = {
  // The name before the rename (OpenAI reserves the function name "python").
  PYTHON: "python",
  RUN_PYTHON: "run_python",
} as const;

export const isCodeInterpreterToolType = (toolType: string): boolean =>
  (Object.values(CODE_INTERPRETER_TOOL_TYPES) as string[]).includes(toolType);

// tool_type of the argument deltas that stream a code mode program
export const CODE_MODE_TOOL_TYPE = "execute_code";

// tool_type of the argument deltas that stream an image generation prompt
export const IMAGE_GENERATION_TOOL_TYPE = "generate_image";

// tool_type of the argument deltas that stream a visual's title and code
export const SHOW_WIDGET_TOOL_TYPE = "show_widget";

// Basic Message Packets
export interface UserMessage extends BaseObj {
  type: "user_message";
  id: string;
  message: string;
  mentions: RecordedMention[];
}

/** The user connected an app from a connect card, and the step after this
 * packet read it: the agent learned of it there. */
export interface IntegrationConnected extends BaseObj {
  type: "integration_connected";
  id: string;
  integration_id: number;
  name: string;
}

export interface MessageStart extends BaseObj {
  id: string;
  type: "message_start";
  content: string;

  final_documents: OnyxDocument[] | null;
  pre_answer_processing_seconds?: number;
}

export interface MessageDelta extends BaseObj {
  content: string;
  type: "message_delta";
}

export interface MessageEnd extends BaseObj {
  type: "message_end";
}

// Control Packets
export enum StopReason {
  FINISHED = "finished",
  USER_CANCELLED = "user_cancelled",
  /** The turn reached its execution deadline. */
  TIMED_OUT = "timed_out",
  /** The stream ended while tool calls wait for the user: approval decisions
   * or answers to questions. The response continues in a new stream after
   * them. */
  AWAITING_USER = "awaiting_user",
  /** The system ended the response while its approval requests waited, as
   * when a scheduled run is not approved in time. */
  APPROVAL_EXPIRED = "approval_expired",
}

export interface Stop extends BaseObj {
  type: "stop";
  stop_reason?: StopReason;
}

export interface SectionEnd extends BaseObj {
  type: "section_end";
  /** Set by the client on an end that it adds itself, for a call that a stop
   * or a later step cut off. The server never sends it. */
  synthetic?: boolean;
}

export interface PacketError extends BaseObj {
  type: "error";
  message?: string;
}

// Specific tool packets
export interface SearchToolStart extends BaseObj {
  type: "search_tool_start";
  is_internet_search?: boolean;
}

export interface SearchToolQueriesDelta extends BaseObj {
  type: "search_tool_queries_delta";
  queries: string[];
}

export interface SearchToolFilterDelta extends BaseObj {
  type: "search_tool_filter_delta";
  // Connector/source values this search is scoped to (empty == all)
  sources: string[];
  // Applied time window as ISO datetime strings; either bound may be open-ended
  time_filter_start?: string | null;
  time_filter_end?: string | null;
}

export interface SearchToolDocumentsDelta extends BaseObj {
  type: "search_tool_documents_delta";
  documents: OnyxDocument[];
}

export type ImageShape = "square" | "landscape" | "portrait";

export interface GeneratedImage {
  file_id: string;
  url: string;
  revised_prompt: string;
  shape?: ImageShape;
}

export interface ImageGenerationToolStart extends BaseObj {
  type: "image_generation_start";
}

export interface ImageGenerationToolDelta extends BaseObj {
  type: "image_generation_final";
  images: GeneratedImage[];
}

export interface PythonToolStart extends BaseObj {
  type: "python_tool_start";
  code: string;
}

export interface PythonToolDelta extends BaseObj {
  type: "python_tool_delta";
  stdout: string;
  stderr: string;
  file_ids: string[];
  exit_code?: number | null;
}

export interface ToolCallArgumentDelta extends BaseObj {
  type: "tool_call_argument_delta";
  tool_type: string;
  tool_id: string;
  argument_deltas: Record<string, unknown>;
}

export interface FetchToolStart extends BaseObj {
  type: "open_url_start";
}

export interface FetchToolUrls extends BaseObj {
  type: "open_url_urls";
  urls: string[];
}

export interface FetchToolDocuments extends BaseObj {
  type: "open_url_documents";
  documents: OnyxDocument[];
  /** The requested URLs (as in `open_url_urls`) these documents answer. */
  urls?: string[];
}

// Custom Tool Packets
export interface CustomToolErrorInfo {
  is_auth_error: boolean;
  is_unreachable: boolean;
  status_code: number | null;
  message: string;
}

export interface CustomToolStart extends BaseObj {
  type: "custom_tool_start";
  // The name the model calls; custom and MCP tools use a qualified name.
  tool_name: string;
  // The name users see.
  display_name: string;
  tool_id?: number | null;
}

export interface CustomToolArgs extends BaseObj {
  type: "custom_tool_args";
  tool_name: string;
  tool_args: Record<string, any>;
}

export interface CustomToolDelta extends BaseObj {
  type: "custom_tool_delta";
  tool_name: string;
  tool_id?: number | null;
  /** Set for a tool with no tool row: the integration of the action. */
  integration_id?: number | null;
  /** The kind of that integration; "mcp" wraps its payload. */
  integration_kind?: "mcp" | "api" | null;
  response_type: string;
  data?: any;
  file_ids?: string[] | null;
  /** The names and types of `file_ids`, when the tool knows them. */
  files?: ToolResultFile[] | null;
  error?: CustomToolErrorInfo | null;
}

/** A file that a tool result saved, such as an image of an MCP result. */
export interface ToolResultFile {
  file_id: string;
  name: string;
  mime_type: string;
}

// A call that failed without public error details (backend
// CUSTOM_TOOL_ERROR_RESPONSE_TYPE): the model got the reason, the user does not.
export const CUSTOM_TOOL_ERROR_RESPONSE_TYPE = "error";

/** Whether a custom tool result says that the call failed. */
export function isFailedCustomToolDelta(delta: CustomToolDelta): boolean {
  return (
    Boolean(delta.error) ||
    delta.response_type === CUSTOM_TOOL_ERROR_RESPONSE_TYPE
  );
}

/** One custom tool call, read from its packets. */
export interface CustomToolCallState {
  /** The latest arguments, or null before any arrive. */
  args: Record<string, unknown> | null;
  failed: boolean;
  /** The call ended, by its section end or by an error. */
  isComplete: boolean;
}

/** Reads one custom tool call's state from the packets of that call. */
export function readCustomToolCall(
  packets: readonly Packet[]
): CustomToolCallState {
  const call: CustomToolCallState = {
    args: null,
    failed: false,
    isComplete: false,
  };
  for (const { obj } of packets) {
    if (obj.type === PacketType.CUSTOM_TOOL_ARGS) {
      call.args = obj.tool_args;
    } else if (
      obj.type === PacketType.CUSTOM_TOOL_DELTA &&
      isFailedCustomToolDelta(obj)
    ) {
      call.failed = true;
    } else if (obj.type === PacketType.ERROR) {
      call.failed = true;
      call.isComplete = true;
    } else if (obj.type === PacketType.SECTION_END) {
      call.isComplete = true;
    }
  }
  return call;
}

// File Reader Packets
export interface FileReaderStart extends BaseObj {
  type: "file_reader_start";
}

export interface FileReaderResult extends BaseObj {
  type: "file_reader_result";
  file_name: string;
  file_id: string;
  start_char: number;
  end_char: number;
  total_chars: number;
  preview_start: string;
  preview_end: string;
}
// Memory Tool Packets
export type MemoryCommand =
  | "list"
  | "read"
  | "write"
  | "create"
  | "str_replace"
  | "append"
  | "delete"
  | "remember"
  | "view"
  | "insert"
  | "rename"
  | "search_chats"
  | "search_past_chats"
  | "search_personal_context"
  | "recent_chats"
  | "read_chat";

export interface MemoryToolStart extends BaseObj {
  type: "memory_tool_start";
  command?: MemoryCommand | null;
  path?: string | null;
  query?: string | null;
}

/** A finished memory call; failed calls send none. */
export interface MemoryToolDelta extends BaseObj {
  type: "memory_tool_delta";
  command: MemoryCommand;
  path: string | null;
  query?: string | null;
  /** Whether the call changed memory; absent in calls saved before it was reported. */
  changed?: boolean | null;
}

export interface MemoryToolNoAccess extends BaseObj {
  type: "memory_tool_no_access";
}

// Postgres Tool Packets
// The arguments of a postgres_query call, as the model sent them.
export type PostgresToolQueryScalar = string | number | boolean | null;
// Text and id filters may hold a list of values, any of which may match.
export type PostgresToolQueryValue =
  | PostgresToolQueryScalar
  | PostgresToolQueryScalar[];
export interface PostgresToolQuery {
  table?: PostgresToolQueryValue;
  count?: PostgresToolQueryValue;
  group_by?: PostgresToolQueryValue;
  limit?: PostgresToolQueryValue;
  cursor?: PostgresToolQueryValue;
  source_type?: PostgresToolQueryValue;
  title_contains?: PostgresToolQueryValue;
  description_contains?: PostgresToolQueryValue;
  name_contains?: PostgresToolQueryValue;
  content_contains?: PostgresToolQueryValue;
  updated_after?: PostgresToolQueryValue;
  updated_before?: PostgresToolQueryValue;
  created_after?: PostgresToolQueryValue;
  created_before?: PostgresToolQueryValue;
  sent_after?: PostgresToolQueryValue;
  sent_before?: PostgresToolQueryValue;
  owned_by?: PostgresToolQueryValue;
  parent_hierarchy_node_id?: PostgresToolQueryValue;
  parent_id?: PostgresToolQueryValue;
  node_type?: PostgresToolQueryValue;
  message_type?: PostgresToolQueryValue;
  chat_message_id?: PostgresToolQueryValue;
  cited_only?: PostgresToolQueryValue;
}

export interface PostgresToolStart extends BaseObj {
  type: "postgres_tool_start";
  // The call's arguments, for the step's query summary.
  query?: PostgresToolQuery;
}

/** The guide step of a visual: the guide's modules that the model read. */
export interface WidgetGuideStart extends BaseObj {
  type: "widget_guide_start";
  modules: string[];
}

/**
 * A visual, once its call's arguments are complete, and on replay. `complete`
 * is false when the run stopped during the call: `widget_code` is then the
 * part that was written.
 */
export interface ShowWidgetStart extends BaseObj {
  type: "show_widget_start";
  title: string;
  widget_code: string;
  complete: boolean;
}

export interface PostgresToolDocuments extends BaseObj {
  type: "postgres_tool_documents";
  documents: OnyxDocument[];
  // Set for a failed query, which has no documents. Empty when the
  // backend withholds the text.
  error?: string | null;
}

// Reasoning Packets
export interface ReasoningStart extends BaseObj {
  type: "reasoning_start";
}

export interface ReasoningDelta extends BaseObj {
  type: "reasoning_delta";
  reasoning: string;
}

export interface ReasoningDone extends BaseObj {
  type: "reasoning_done";
}

// Citation Packets
export interface StreamingCitation {
  citation_num: number;
  document_id: string;
}

export interface CitationStart extends BaseObj {
  type: "citation_start";
}

// Individual citation info packet (sent during streaming from backend)
export interface CitationInfo extends BaseObj {
  type: "citation_info";
  citation_number: number;
  document_id: string;
}

// Deep Research Plan Packets
export interface DeepResearchPlanStart extends BaseObj {
  type: "deep_research_plan_start";
}

export interface DeepResearchPlanDelta extends BaseObj {
  type: "deep_research_plan_delta";
  content: string;
}

export interface ResearchAgentStart extends BaseObj {
  type: "research_agent_start";
  research_task: string;
}

export interface IntermediateReportStart extends BaseObj {
  type: "intermediate_report_start";
}

export interface IntermediateReportDelta extends BaseObj {
  type: "intermediate_report_delta";
  content: string;
}

export interface IntermediateReportCitedDocs extends BaseObj {
  type: "intermediate_report_cited_docs";
  cited_docs: OnyxDocument[] | null;
}

// Sandbox Tool Packets
export interface ExecCommandStart extends BaseObj {
  type: "exec_command_start";
  cmd: string;
  workdir: string | null;
}

export interface WriteStdinStart extends BaseObj {
  type: "write_stdin_start";
  session_id: string;
  // Empty when the call only polls the session for output
  chars: string;
}

// Live stdout and stderr in arrival order: a preview that exec_end's output
// replaces. A replay sends no deltas.
export interface ExecOutputDelta extends BaseObj {
  type: "exec_output_delta";
  text: string;
}

export type ExecCompletion =
  | "exited"
  | "signaled"
  | "canceled"
  | "deadline_exceeded";

export interface ExecEnd extends BaseObj {
  type: "exec_end";
  exit_code: number | null;
  completion: ExecCompletion | null;
  // Set while the process keeps running after the call returned
  session_id: string | null;
  wall_time_seconds: number | null;
  truncated: boolean;
  // The saved output the model saw (head and tail when cut to its character
  // budget), or, when the output went to the sandbox VM, its head and tail
  // with a plain note; null only with error
  output: string | null;
  // Set when the call failed and has no process result
  error: string | null;
}

// The names of the backend's file tools (sandbox_tools.py)
export type FileToolName =
  | "apply_patch"
  | "edit"
  | "write"
  // The skill authoring tools, which change files of the user's skills
  | "skill_apply_patch"
  | "skill_edit"
  | "skill_write";

// What a file tool call's arguments hold while the model streams them; the
// call's start packet follows
export interface FileToolProgress extends BaseObj {
  type: "file_tool_progress";
  tool_name: FileToolName;
  // The files the arguments name so far, in order
  paths: string[];
}

export interface ApplyPatchStart extends BaseObj {
  type: "apply_patch_start";
  patch: string;
  // The file tool that made the change; it names the card
  tool_name: FileToolName;
}

export interface ApplyPatchFileChange {
  path: string;
  change: "add" | "update" | "delete";
  move_path: string | null;
}

// A skill that a skill file tool call created or saved
export interface ChangedSkill {
  id: string;
  name: string;
  created: boolean;
  // False when the files equal the skill's current version
  changed: boolean;
}

export interface ApplyPatchEnd extends BaseObj {
  type: "apply_patch_end";
  files: ApplyPatchFileChange[];
  error: string | null;
  // Set by the skill file tools; absent for the sandbox file tools
  skills?: ChangedSkill[] | null;
}

// A file that a publishing call asks for, as the model wrote it
export interface PublishFileArgument {
  path: string;
  title: string | null;
}

export interface PublishFilesStart extends BaseObj {
  type: "publish_files_start";
  // Empty when the call's arguments are not valid
  files: PublishFileArgument[];
  description: string | null;
}

// A file that a publish copied from the sandbox; it downloads from
// /api/chat/file/{file_id}
export interface PublishedFile {
  file_id: string;
  // The file name, which the download keeps
  name: string;
  title: string | null;
  // Absolute and normalized in the sandbox
  path: string;
  // The path to show: relative to the chat's working directory, or the whole
  // path outside it
  display_path: string;
  size: number;
  mime_type: string;
  // The artifact: every publish of one path in the chat. Null in details
  // saved without it; such a file is its own artifact.
  artifact_id: string | null;
  // The publish's number in its artifact, from 1. Null with artifact_id.
  version: number | null;
  // The root chat that owns the artifact, which can be another chat than the
  // one that published this version. Null or absent in details saved without
  // it: such a file is the publishing chat's own.
  chat_id?: string | null;
  // A JPEG of the first page of a PDF, PowerPoint or Word file that rendered
  // when it was published, from /api/chat/file/{thumbnail_file_id}
  thumbnail_file_id: string | null;
}

export interface PublishFilesEnd extends BaseObj {
  type: "publish_files_end";
  // In the order of the start's files; empty when the call failed
  files: PublishedFile[];
  error: string | null;
}

// Code Mode Packets
export type CodeModeStatus =
  | "running"
  | "completed"
  | "failed"
  | "timed_out"
  | "terminated"
  | "cancelled";

export interface CodeModeStart extends BaseObj {
  type: "code_mode_start";
  // Empty on later observations of a cell
  code: string;
  // From the call arguments: null for a run call, whose cell gets its id when it runs
  cell_id?: number | null;
  // 0 starts a cell (a run call); 1 continues one (a wait call)
  observation?: number;
}

export interface CodeModeDelta extends BaseObj {
  type: "code_mode_delta";
  // Appended to the stdout of earlier deltas, or replaces it when replace_stdout is set
  stdout: string;
  // Set on a final delta whose saved stdout differs from the streamed stdout
  replace_stdout?: boolean;
  result?: string | null;
  error?: string | null;
  // Set only on the final delta
  status?: CodeModeStatus | null;
  duration_seconds?: number | null;
  tool_call_count?: number | null;
  // Keys the program saved with store(); set only on the final delta
  stored_keys?: string[] | null;
  // Exact cell and observation; set only on the final delta
  cell_id?: number | null;
  observation?: number | null;
  // Set on the closing record of a cell that ran past its last observation
  response_ended?: boolean;
}

export type ChatObj = MessageStart | MessageDelta | MessageEnd;

export type StopObj = Stop;

// Connection keepalive emitted during silent stretches; carries no run state
export interface ChatHeartbeat extends BaseObj {
  type: "chat_heartbeat";
}

export type ChatHeartbeatObj = ChatHeartbeat;

// Ends the replayed prefix of a continuation stream; carries no run state
export interface ReplayEnd extends BaseObj {
  type: "replay_end";
}

export type SectionEndObj = SectionEnd;

export type PacketErrorObj = PacketError;

// Specific tool objects
export type SearchToolObj =
  | SearchToolStart
  | SearchToolQueriesDelta
  | SearchToolFilterDelta
  | SearchToolDocumentsDelta
  | SectionEnd
  | PacketError;
export type ImageGenerationToolObj =
  | ImageGenerationToolStart
  | ImageGenerationToolDelta
  | ToolCallArgumentDelta
  | SectionEnd
  | PacketError;
export type PythonToolObj =
  | PythonToolStart
  | PythonToolDelta
  | ToolCallArgumentDelta
  | SectionEnd
  | PacketError;
export type FetchToolObj =
  | FetchToolStart
  | FetchToolUrls
  | FetchToolDocuments
  | SectionEnd
  | PacketError;
export type CustomToolObj =
  | CustomToolStart
  | CustomToolArgs
  | CustomToolDelta
  | SectionEnd
  | PacketError;
export type FileReaderToolObj =
  | FileReaderStart
  | FileReaderResult
  | SectionEnd
  | PacketError;
export type MemoryToolObj =
  | MemoryToolStart
  | MemoryToolDelta
  | MemoryToolNoAccess
  | SectionEnd
  | PacketError;
export type ExecToolObj =
  | ExecCommandStart
  | WriteStdinStart
  | ExecOutputDelta
  | ExecEnd
  | SectionEnd
  | PacketError;
export type ApplyPatchToolObj =
  | FileToolProgress
  | ApplyPatchStart
  | ApplyPatchEnd
  | SectionEnd
  | PacketError;
export type PostgresToolObj =
  | PostgresToolStart
  | PostgresToolDocuments
  | SectionEnd
  | PacketError;
export type WidgetGuideToolObj = WidgetGuideStart | SectionEnd | PacketError;
export type ShowWidgetToolObj =
  | ShowWidgetStart
  | ToolCallArgumentDelta
  | SectionEnd
  | PacketError;
export type PublishFilesToolObj =
  | PublishFilesStart
  | PublishFilesEnd
  | SectionEnd
  | PacketError;
export type NewToolObj =
  | SearchToolObj
  | ImageGenerationToolObj
  | PythonToolObj
  | FetchToolObj
  | CustomToolObj
  | FileReaderToolObj
  | MemoryToolObj
  | ExecToolObj
  | ApplyPatchToolObj
  | PostgresToolObj
  | WidgetGuideToolObj
  | ShowWidgetToolObj
  | PublishFilesToolObj;

export type ReasoningObj =
  | ReasoningStart
  | ReasoningDelta
  | ReasoningDone
  | SectionEnd
  | PacketError;

export type CitationObj =
  | CitationStart
  | CitationInfo
  | SectionEnd
  | PacketError;

export type DeepResearchPlanObj =
  | DeepResearchPlanStart
  | DeepResearchPlanDelta
  | SectionEnd
  | PacketError;

export type ResearchAgentObj =
  | ResearchAgentStart
  | IntermediateReportStart
  | IntermediateReportDelta
  | IntermediateReportCitedDocs
  | SectionEnd
  | PacketError;

// Nested tool packets of a code mode group are in NewToolObj
export type CodeModeObj =
  | CodeModeStart
  | CodeModeDelta
  | ToolCallArgumentDelta
  | SectionEnd
  | PacketError;

export interface ToolCallDebug extends BaseObj {
  type: "tool_call_debug";
  tool_call_id: string;
  tool_name: string;
  tool_args: Record<string, unknown>;
}

// Tool Approval Packets
export interface ToolApprovalRequest extends BaseObj {
  type: "tool_approval_request";
  approval_id: string;
  tool_call_id: string;
  tool_name: string;
  display_name: string;
  arguments: Record<string, unknown>;
  /** False when the card must not offer "approve for this chat". */
  can_approve_for_chat?: boolean;
  /** The background subagent that made the request; null for the reply's own
   * calls. Such a request waits on its own: no stop of the reply closes it. */
  agent_name: string | null;
  /** An app request of a command that the call waits on: the card offers
   * "approve for this command" in place of "approve for this chat". */
  can_approve_for_command?: boolean;
  /** The integration of a chat tool call's request, or the app of a command's. */
  app_name?: string | null;
  /** When a command's request expires. */
  expires_at?: string | null;
  /** Why a plugin hook asked to confirm the call. */
  reason?: string | null;
}

export interface ToolApprovalResolved extends BaseObj {
  type: "tool_approval_resolved";
  approval_id: string;
  // "approved_for_chat": approved by a grant for the chat's later calls of the
  // tool. "approved_for_command": approved by a grant for the command's later
  // requests of the action. "disabled": an approval found the tool disabled,
  // so the call did not run. "cancelled": the call stopped waiting because its
  // run or cell stopped.
  outcome:
    | "approved"
    | "approved_for_chat"
    | "approved_for_command"
    | "rejected"
    | "disabled"
    | "cancelled";
  // The Auto Approve Model approved the call ("approved"), for `reason`.
  auto_approved?: boolean;
  reason?: string | null;
}

export type ToolApprovalObj = ToolApprovalRequest | ToolApprovalResolved;

// Question Packets
export interface ToolQuestionOption {
  label: string;
  description: string;
}

/** The app that a connect card offers: an integration, or a catalog entry
 * that nobody set up (`catalog_key`). */
export interface ConnectTarget {
  integration_id: number | null;
  catalog_key?: string | null;
  name: string;
  /** Only an admin can make the integration usable: no sign-in button. */
  needs_admin?: boolean;
  /** The scopes that the next sign-in asks for. */
  scopes?: string[];
}

export interface ToolQuestion {
  id: string;
  /** A short label, at most 12 characters. */
  header: string;
  question: string;
  /** In the model's order; a recommended option comes first. */
  options: ToolQuestionOption[];
  /** The user can choose several options; otherwise at most one. */
  multi_select: boolean;
  /** Set on the one question of a connect request: its card connects this
   * integration, and its two options are the outcomes. */
  connect?: ConnectTarget | null;
  /** A typed field that the user fills in place of options (a field of an
   * MCP server's form); its text goes in `value`. */
  input?: ToolQuestionInput | null;
  /** The user can leave the question unanswered. */
  optional?: boolean;
  /** The option labels, or the one text of `input`, that the card fills
   * first. */
  defaults?: string[];
  /** The description of a form field, when it says more than its title
   * (`question`). */
  description?: string | null;
}

/** A question call waits for the user's answers; placed at the call. */
export interface ToolQuestionRequest extends BaseObj {
  type: "tool_question_request";
  question_request_id: string;
  tool_call_id: string;
  questions: ToolQuestion[];
  /** The background subagent that asks; null for the reply's own calls. Its
   * questions wait on their own: no stop of the reply closes them. */
  agent_name: string | null;
  /** Set on the form of an MCP server; the card can decline it. */
  elicitation?: ElicitationPrompt | null;
}

/**
 * How a question call ended: answered on its card (`answers`) or by a message
 * that the user typed in the chat (`message`), or cancelled because its run
 * stopped first.
 */
export interface ToolQuestionResolved extends BaseObj {
  type: "tool_question_resolved";
  question_request_id: string;
  outcome: "answered" | "declined" | "cancelled";
  answered_via?: "card" | "message" | null;
  answers?: ToolQuestionAnswer[] | null;
  message?: string | null;
}

export type ToolQuestionObj = ToolQuestionRequest | ToolQuestionResolved;

// Union type for all possible streaming objects
export type ObjTypes =
  | UserMessage
  | IntegrationConnected
  | ToolCallDebug
  | ChatObj
  | NewToolObj
  | ReasoningObj
  | StopObj
  | ChatHeartbeatObj
  | ReplayEnd
  | SectionEndObj
  | CitationObj
  | DeepResearchPlanObj
  | ResearchAgentObj
  | CodeModeObj
  | ToolApprovalObj
  | ToolQuestionObj
  | PacketErrorObj
  | CitationObj;

// Placement interface for packet positioning
export interface Placement {
  turn_index: number;
  tab_index?: number; // For parallel tool calls - tools with same turn_index but different tab_index run in parallel
  sub_turn_index?: number | null;
  model_index?: number | null; // For multi-model answer generation - identifies which model produced this packet
}

// Packet wrapper for streaming objects
export interface Packet {
  placement: Placement;
  obj: ObjTypes;
}

export interface ChatPacket {
  placement: Placement;
  obj: ChatObj;
}

export interface StopPacket {
  placement: Placement;
  obj: StopObj;
}

export interface CitationPacket {
  placement: Placement;
  obj: CitationObj;
}

// New specific tool packet types
export interface SearchToolPacket {
  placement: Placement;
  obj: SearchToolObj;
}

export interface ImageGenerationToolPacket {
  placement: Placement;
  obj: ImageGenerationToolObj;
}

export interface PythonToolPacket {
  placement: Placement;
  obj: PythonToolObj;
}

export interface FetchToolPacket {
  placement: Placement;
  obj: FetchToolObj;
}

export interface CustomToolPacket {
  placement: Placement;
  obj: CustomToolObj;
}

export interface FileReaderToolPacket {
  placement: Placement;
  obj: FileReaderToolObj;
}
export interface ExecToolPacket {
  placement: Placement;
  obj: ExecToolObj;
}

export interface ApplyPatchToolPacket {
  placement: Placement;
  obj: ApplyPatchToolObj;
}

export interface PublishFilesToolPacket {
  placement: Placement;
  obj: PublishFilesToolObj;
}

export interface MemoryToolPacket {
  placement: Placement;
  obj: MemoryToolObj;
}

export interface PostgresToolPacket {
  placement: Placement;
  obj: PostgresToolObj;
}

export interface ReasoningPacket {
  placement: Placement;
  obj: ReasoningObj;
}

export interface SectionEndPacket {
  placement: Placement;
  obj: SectionEndObj;
}

export interface DeepResearchPlanPacket {
  placement: Placement;
  obj: DeepResearchPlanObj;
}

export interface ResearchAgentPacket {
  placement: Placement;
  obj: ResearchAgentObj;
}

/** Transport cursor for the complete packet prefix preceding this record. */
export interface StreamCursor {
  stream_id: number;
  next_cursor: number;
  replay_complete: boolean;
}

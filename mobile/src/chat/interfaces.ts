import { Packet } from "./streamingModels";

export type MessageType =
  "user" | "assistant" | "agent_results" | "system" | "error";

export type ChatState =
  "input" | "loading" | "streaming" | "uploading" | "settling" | "unconfirmed";

export enum ChatFileType {
  IMAGE = "image",
  DOCUMENT = "document",
  PLAIN_TEXT = "plain_text",
  TABULAR = "tabular",
  USER_KNOWLEDGE = "user_knowledge",
}

export interface FileDescriptor {
  id: string;
  type: ChatFileType;
  name?: string | null;
  user_file_id?: string | null;
  isUploading?: boolean;
}

export interface Message {
  responseStatus?:
    | "running"
    | "suspended"
    | "complete"
    | "limit"
    | "cancelled"
    | "error"
    | null;
  messageId?: number;
  nodeId: number;
  parentNodeId: number | null;
  childrenNodeIds?: number[];
  latestChildNodeId?: number | null;
  type: MessageType;
  message: string;
  files: FileDescriptor[];
  packets: Packet[];
  errorCode?: string | null;
  streamingStartedAt?: number;
  processingDurationSeconds?: number | null;
}

export interface BackendMessage {
  response_status?: Message["responseStatus"];
  message_id: number;
  message_type: string;
  parent_message: number | null;
  latest_child_message: number | null;
  message: string;
  files: FileDescriptor[];
  time_sent: string;
  error: string | null;
  processing_duration_seconds?: number | null;
}

export interface ChatStream {
  stream_id: number;
  response_ids: number[];
}

export interface BackendChatSession {
  chat_session_id: string;
  description: string;
  persona_id: number;
  messages: BackendMessage[];
  packets: Packet[][];
  time_created: string;
  time_updated?: string;
  current_stream?: ChatStream | null;
  approvals_version?: string;
}

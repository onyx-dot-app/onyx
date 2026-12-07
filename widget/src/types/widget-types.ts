/**
 * Widget-specific types
 */

import { ResolvedCitation } from "@/types/api-types";
import type { ApprovalEntry } from "@/services/approvals";
import type { QuestionEntry } from "@/services/questions";

/**
 * Returns the bearer credential for a single request. Called before every
 * backend call, so a host can hand back a freshly minted short-lived token.
 */
export type TokenProvider = () => string | Promise<string>;

export interface WidgetConfig {
  backendUrl: string;

  apiKey?: string;

  agentId?: number;
  agentName?: string;
  logo?: string;

  primaryColor?: string;
  backgroundColor?: string;
  textColor?: string;

  mode?: "launcher" | "inline";
  startExpanded?: boolean;

  includeCitations?: boolean;
}

export interface ChatState {
  sessionId?: string;
  messages: ChatMessage[];
  isLoading: boolean;
  error?: string;
}

export interface ChatMessage {
  id: string | number;
  role: "user" | "assistant";
  content: string;
  timestamp: number;
  isStreaming?: boolean;
  citations?: ResolvedCitation[];
  approvals?: ApprovalEntry[];
  questions?: QuestionEntry[];
  awaitingUser?: boolean;
  feedback?: MessageFeedback;
}

export type MessageFeedback = "like" | "dislike";

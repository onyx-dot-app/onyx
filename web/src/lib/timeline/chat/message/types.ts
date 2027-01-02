import { Packet } from "@/app/app/services/streamingModels";
import { FeedbackType } from "@/app/app/types";

export interface MultiModelResponse {
  modelIndex: number;
  provider: string;
  modelName: string;
  displayName: string;
  packets: Packet[];
  packetCount: number;
  nodeId: number;
  messageId?: number;
  timeSent?: string;
  /** The chat saved a summary of its older messages under this answer. */
  contextCompacted?: boolean;

  currentFeedback?: FeedbackType | null;
  isGenerating?: boolean;

  errorMessage?: string | null;
  streamLost?: boolean;
  errorCode?: string | null;
  isRetryable?: boolean;
  errorStackTrace?: string | null;
  errorDetails?: Record<string, any> | null;
}

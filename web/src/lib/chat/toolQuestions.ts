/**
 * The questions that the agent asks the user: how one response's packets
 * show them and what this client knows of a question call.
 */
import {
  ConnectTarget,
  Packet,
  PacketType,
  ToolQuestionRequest,
  ToolQuestionResolved,
} from "@/app/app/services/streamingModels";
import type { ToolQuestionAnswer } from "@onyx-ai/shared/api";
import { type CachedRead, readOnce } from "@/lib/chat/packetReads";

/** What one response's packets say about a question call. */
export interface ToolQuestionEntry {
  turnIndex: number;
  request: ToolQuestionRequest;
  /** Null until the resolution packet arrives. */
  resolution: ToolQuestionResolved | null;
}

export interface ToolQuestionRead {
  entries: ToolQuestionEntry[];
}

const questionReads = new WeakMap<Packet[], CachedRead<ToolQuestionRead>>();
const QUESTION_PACKETS: ReadonlySet<string> = new Set([
  PacketType.TOOL_QUESTION_REQUEST,
  PacketType.TOOL_QUESTION_RESOLVED,
]);
const QUESTION_OUTCOMES: ReadonlySet<string> = new Set<
  ToolQuestionResolved["outcome"]
>(["answered", "declined", "cancelled"]);

/**
 * The question calls in one response's packets and how they ended. As with
 * approvals, only the resolution packet ends a question; a stop does not.
 */
export function readToolQuestions(packets: Packet[]): ToolQuestionRead {
  return readOnce(questionReads, packets, QUESTION_PACKETS, (packets) => {
    const entries = new Map<string, ToolQuestionEntry>();
    const resolutions = new Map<string, ToolQuestionResolved>();
    for (const packet of packets) {
      if (packet.obj.type === PacketType.TOOL_QUESTION_REQUEST) {
        entries.set(packet.obj.question_request_id, {
          turnIndex: packet.placement.turn_index,
          request: packet.obj,
          resolution: null,
        });
      } else if (
        packet.obj.type === PacketType.TOOL_QUESTION_RESOLVED &&
        QUESTION_OUTCOMES.has(packet.obj.outcome)
      ) {
        resolutions.set(packet.obj.question_request_id, packet.obj);
      }
    }
    return {
      entries: Array.from(entries.values(), (entry) => ({
        ...entry,
        resolution: resolutions.get(entry.request.question_request_id) ?? null,
      })),
    };
  });
}

// The labels of a connect request's two answers. Mirrors
// `backend/onyx/tools/tool_implementations/question/models.py`.
export const CONNECT_QUESTION_ID = "connect";
export const CONNECTED_LABEL = "Connect";
export const NOT_CONNECTED_LABEL = "Not now";

/** The integration that a connect request asks the user to connect, or null
 * for the agent's own questions. */
export function connectTarget(
  request: ToolQuestionRequest
): ConnectTarget | null {
  return request.questions.length === 1
    ? (request.questions[0]?.connect ?? null)
    : null;
}

// The labels of a browser switch request's two answers. Mirrors
// `backend/onyx/db/question_request.py`.
export const BROWSER_SWITCH_QUESTION_ID = "browser_switch";
export const SWITCH_LABEL = "Switch";
export const NOT_SWITCHED_LABEL = "Not now";

/** The browser that a browser switch request offers, or null for any other
 * question. */
export function browserSwitchTarget(
  request: ToolQuestionRequest
): "chrome" | "sandbox" | null {
  return request.questions.length === 1
    ? (request.questions[0]?.browser_switch ?? null)
    : null;
}

/** Whether a request is an offer: it does not pause its response, and only
 * the requests dock shows it. */
export function isOffer(request: ToolQuestionRequest): boolean {
  return (
    connectTarget(request) !== null || browserSwitchTarget(request) !== null
  );
}

/** A timestamp as a local date-time control shows it: local time to the
 * minute, with no time zone. Text that is not a time gives "". */
export function localDateTime(timestamp: string): string {
  const time = new Date(timestamp);
  return Number.isNaN(time.getTime())
    ? ""
    : new Date(time.getTime() - time.getTimezoneOffset() * 60_000)
        .toISOString()
        .slice(0, 16);
}

/** Whether a connect request's answers say that the user connected. */
export function saysConnected(
  answers: readonly ToolQuestionAnswer[] | null | undefined
): boolean {
  return (answers ?? []).some((answer) =>
    answer.option_labels?.includes(CONNECTED_LABEL)
  );
}

/**
 * What this client learned of a question call before its resolution
 * arrives. "closed": nothing waits for an answer any more, and this client
 * does not know how it ended.
 */
export type ToolQuestionStatus =
  | { kind: "closed" }
  | { kind: "declined" }
  | {
      kind: "answered";
      /** The card's answers, in the order of the questions. */
      answers: ToolQuestionAnswer[] | null;
      /** The text that the user typed in the chat instead of the card. */
      message: string | null;
    };

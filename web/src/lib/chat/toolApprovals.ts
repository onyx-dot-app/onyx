/**
 * The tool requests of a chat that wait on the user: approval requests and
 * the questions that the agent asks. Both read from a response's packets and
 * wait in the requests dock above the input bar; the step of the call that
 * asked shows its request's state in place.
 */
import { createContext } from "react";
import { create } from "zustand";
import {
  Packet,
  PacketType,
  ToolApprovalRequest,
  ToolApprovalResolved,
  ToolQuestionRequest,
} from "@/app/app/services/streamingModels";
import {
  getLatestMessageChain,
  type MessageTreeState,
} from "@/app/app/services/messageTree";
import { getMultiModelChildren } from "@/lib/timeline/chat/message/multiModel";
import type { Message } from "@/app/app/types";
import type { ApprovalStatus } from "@/lib/approvals/types";
import type { ApprovalDecisionResponse } from "@/lib/chat/types";
import { type CachedRead, readOnce } from "@/lib/chat/packetReads";
import {
  PENDING_QUESTION,
  readToolQuestions,
  type ToolQuestionCall,
  type ToolQuestionStatus,
} from "@/lib/chat/toolQuestions";

/** What one response's packets say about an approval request. */
export interface ToolApprovalEntry {
  turnIndex: number;
  tabIndex: number;
  /** The call's index in a code mode program, when the packet carries it. */
  subTurnIndex: number | null;
  request: ToolApprovalRequest;
  /** Null until the resolution packet arrives. */
  outcome: ToolApprovalResolved["outcome"] | null;
  /** The Auto Approve Model approved the request. */
  autoApproved: boolean;
  /** The model's reason for an auto approval. */
  reason: string | null;
}

/** Where a call sits in its response, which names the step that shows it. */
export type ToolCallPlacement = Pick<
  ToolApprovalEntry,
  "turnIndex" | "tabIndex" | "subTurnIndex"
>;

const OUTCOMES: ReadonlySet<string> = new Set<ToolApprovalResolved["outcome"]>([
  "approved",
  "approved_for_chat",
  "approved_for_command",
  "rejected",
  "disabled",
  "cancelled",
]);

export interface ToolApprovalRead {
  entries: ToolApprovalEntry[];
}

const approvalReads = new WeakMap<Packet[], CachedRead<ToolApprovalRead>>();
const APPROVAL_PACKETS: ReadonlySet<string> = new Set([
  PacketType.TOOL_APPROVAL_REQUEST,
  PacketType.TOOL_APPROVAL_RESOLVED,
]);

/**
 * The requests in one response's packets and their outcomes. A resolution
 * without a known outcome counts as no resolution. A stop changes nothing:
 * the server resolves every request that it ends, also as "cancelled".
 */
export function readToolApprovals(packets: Packet[]): ToolApprovalRead {
  return readOnce(approvalReads, packets, APPROVAL_PACKETS, (packets) => {
    const entries = new Map<string, ToolApprovalEntry>();
    const outcomes = new Map<string, ToolApprovalResolved>();
    for (const packet of packets) {
      if (packet.obj.type === PacketType.TOOL_APPROVAL_REQUEST) {
        entries.set(packet.obj.approval_id, {
          turnIndex: packet.placement.turn_index,
          tabIndex: packet.placement.tab_index ?? 0,
          subTurnIndex: packet.placement.sub_turn_index ?? null,
          request: packet.obj,
          outcome: null,
          autoApproved: false,
          reason: null,
        });
      } else if (
        packet.obj.type === PacketType.TOOL_APPROVAL_RESOLVED &&
        OUTCOMES.has(packet.obj.outcome)
      ) {
        outcomes.set(packet.obj.approval_id, packet.obj);
      }
    }
    return {
      entries: Array.from(entries.values(), (entry) => {
        const resolved = outcomes.get(entry.request.approval_id);
        return {
          ...entry,
          outcome: resolved?.outcome ?? null,
          autoApproved: resolved?.auto_approved === true,
          reason: resolved?.reason ?? null,
        };
      }),
    };
  });
}

/** Whether the response's packets hold an approval request or a question. */
export function asksUser(packets: Packet[]): boolean {
  return (
    readToolApprovals(packets).entries.length > 0 ||
    readToolQuestions(packets).entries.length > 0
  );
}

/** Whether the call never ran because its approval did not pass. A
 *  background agent's request shows in the card of the call that started
 *  it, which ran. */
export function approvalStoppedCall(packets: Packet[]): boolean {
  return readToolApprovals(packets).entries.some(
    (entry) =>
      entry.request.agent_name === null &&
      (entry.outcome === "rejected" ||
        entry.outcome === "disabled" ||
        entry.outcome === "cancelled")
  );
}

/** Whether the server still waits for a decision on the request. */
export function awaitsDecision(entry: ToolApprovalEntry): boolean {
  return entry.outcome === null;
}

/** Why a call did not run: its approval request ended without approval. */
export type NotRunReason = "rejected" | "disabled" | "cancelled";

/**
 * What a step shows of the requests that its call made: a request that still
 * waits for this client, or the reason the call did not run. Only the
 * resolution packet ends a request; before it arrives, a decision or answer
 * that this client sent ends the wait.
 */
export type StepRequestState =
  | { kind: "waiting"; awaits: "approval" | "answer" }
  | { kind: "notRun"; reason: NotRunReason }
  | null;

export function stepRequestState(
  packets: Packet[],
  localStatuses: ReadonlyMap<string, ApprovalStatus>,
  localAnswers: ReadonlyMap<string, ToolQuestionStatus>
): StepRequestState {
  const approvals = readToolApprovals(packets).entries;
  if (
    approvals.some(
      (entry) =>
        entry.outcome === null && !localStatuses.has(entry.request.approval_id)
    )
  )
    return { kind: "waiting", awaits: "approval" };
  if (
    readToolQuestions(packets).entries.some(
      (entry) =>
        entry.resolution === null &&
        !localAnswers.has(entry.request.question_request_id)
    )
  )
    return { kind: "waiting", awaits: "answer" };
  // A background agent's request shows on the call that started the agent,
  // which ran.
  for (const entry of approvals) {
    if (entry.request.agent_name !== null) continue;
    const local = localStatuses.get(entry.request.approval_id);
    const reason =
      entry.outcome === null
        ? local === "rejected" || local === "disabled"
          ? local
          : null
        : entry.outcome === "rejected" ||
            entry.outcome === "disabled" ||
            entry.outcome === "cancelled"
          ? entry.outcome
          : null;
    if (reason !== null) return { kind: "notRun", reason };
  }
  return null;
}

/**
 * What a reply waits for, for its timeline header: this viewer's approval or
 * answer, or the owner's when the viewer only reads the chat.
 */
export type AwaitingUser =
  | "approval"
  | "answer"
  | "ownerApproval"
  | "ownerAnswer";

/**
 * Whether this viewer decides the chat's requests. A shared chat's viewer
 * only reads them; the chat's owner decides them.
 */
export const ToolRequestDeciderContext = createContext(true);

/** A request that waits for the user, and the response that holds it. */
export type WaitingToolRequest = {
  turnIndex: number;
  response: Message;
  /** The response is one answer of a multi-model turn. */
  multiModel: boolean;
} & (
  | { kind: "approval"; request: ToolApprovalRequest }
  | { kind: "question"; request: ToolQuestionRequest }
);

/**
 * Every approval request and question on the selected branch that the server
 * has not resolved, the reply's own and its background subagents', oldest
 * response first and by turn within a response.
 */
export function readWaitingToolRequests(
  tree: MessageTreeState
): WaitingToolRequest[] {
  const waiting: WaitingToolRequest[] = [];
  function collect(response: Message, multiModel: boolean) {
    const found: WaitingToolRequest[] = [];
    for (const entry of readToolApprovals(response.packets).entries) {
      if (awaitsDecision(entry))
        found.push({
          kind: "approval",
          turnIndex: entry.turnIndex,
          request: entry.request,
          response,
          multiModel,
        });
    }
    for (const entry of readToolQuestions(response.packets).entries) {
      if (entry.resolution === null)
        found.push({
          kind: "question",
          turnIndex: entry.turnIndex,
          request: entry.request,
          response,
          multiModel,
        });
    }
    // A stable sort keeps packet order within a turn.
    waiting.push(...found.sort((a, b) => a.turnIndex - b.turnIndex));
  }
  let multiModelQuestion: number | null = null;
  for (const message of getLatestMessageChain(tree)) {
    if (message.type === "user") {
      const answers = getMultiModelChildren(message, tree);
      multiModelQuestion = answers ? message.nodeId : null;
      for (const answer of answers ?? []) collect(answer, true);
    } else if (
      (message.type === "assistant" || message.type === "error") &&
      message.parentNodeId !== multiModelQuestion
    ) {
      collect(message, false);
    }
  }
  return waiting;
}

/** The approval or question request ID of a waiting request. */
export function toolRequestId(item: WaitingToolRequest): string {
  return item.kind === "approval"
    ? item.request.approval_id
    : item.request.question_request_id;
}

/**
 * The requests that the requests dock shows: every request on the selected
 * branch that waits and that this client has not decided or answered,
 * newest first.
 */
export function readDockRequests(
  tree: MessageTreeState,
  localStatuses: ReadonlyMap<string, ApprovalStatus>,
  localAnswers: ReadonlyMap<string, ToolQuestionStatus>
): WaitingToolRequest[] {
  return readWaitingToolRequests(tree)
    .filter((item) =>
      item.kind === "approval"
        ? !localStatuses.has(item.request.approval_id)
        : !localAnswers.has(item.request.question_request_id)
    )
    .reverse();
}

/**
 * The question calls on the selected branch that the server has not
 * resolved, oldest first, each with the status that this client knows. A
 * question that this client already answered, or found closed, keeps its
 * local status until the resolution arrives; only a pending one still
 * waits for the user's answer.
 */
export function readWaitingQuestions(
  tree: MessageTreeState,
  localAnswers: ReadonlyMap<string, ToolQuestionStatus>
): ToolQuestionCall[] {
  return readWaitingToolRequests(tree).flatMap((item) =>
    item.kind === "question"
      ? [
          {
            turnIndex: item.turnIndex,
            request: item.request,
            status:
              localAnswers.get(item.request.question_request_id) ??
              PENDING_QUESTION,
          },
        ]
      : []
  );
}

/** The status the server's answer to this client's decision shows. */
export function decidedStatus(
  response: ApprovalDecisionResponse
): ApprovalStatus {
  if (response.decided_via === "POLICY") return "disabled";
  if (response.decision === "REJECTED") return "rejected";
  return response.decided_via === "SESSION_GRANT" ||
    response.decided_via === "COMMAND_GRANT"
    ? "approvedForSession"
    : "approved";
}

// A nudge whose card is not on screen is dropped instead of firing later.
const NUDGE_TTL_MS = 2000;
let lastNudgeSeq = 0;

interface ToolRequestUiState {
  /** Approval statuses this client learned before the resolution packets
   * arrive. */
  localStatuses: ReadonlyMap<string, ApprovalStatus>;
  /** Question statuses this client learned before the resolution packets
   * arrive. */
  localAnswers: ReadonlyMap<string, ToolQuestionStatus>;
  /** The card to bring into view, by approval or question request ID; `seq`
   * repeats the nudge for the same card. */
  nudge: { requestId: string; seq: number } | null;
  /** Records the status a decision produced until its resolution arrives. */
  recordStatus: (approvalId: string, status: ApprovalStatus) => void;
  /** Records the status an answer produced until its resolution arrives. */
  recordAnswer: (questionRequestId: string, status: ToolQuestionStatus) => void;
  /** Drops statuses that resolution packets now report. */
  forgetStatuses: (requestIds: string[]) => void;
  nudgeRequest: (requestId: string) => void;
  /** Called once the card handled the nudge, so a remount does not repeat it. */
  clearNudge: (seq: number) => void;
}

export const useToolRequestUi = create<ToolRequestUiState>()((set, get) => ({
  localStatuses: new Map(),
  localAnswers: new Map(),
  nudge: null,
  recordStatus: (approvalId, status) =>
    set((state) => ({
      localStatuses: new Map(state.localStatuses).set(approvalId, status),
    })),
  recordAnswer: (questionRequestId, status) =>
    set((state) => ({
      localAnswers: new Map(state.localAnswers).set(questionRequestId, status),
    })),
  forgetStatuses: (requestIds) =>
    set((state) => {
      const update: Partial<ToolRequestUiState> = {};
      if (requestIds.some((id) => state.localStatuses.has(id))) {
        const localStatuses = new Map(state.localStatuses);
        for (const id of requestIds) localStatuses.delete(id);
        update.localStatuses = localStatuses;
      }
      if (requestIds.some((id) => state.localAnswers.has(id))) {
        const localAnswers = new Map(state.localAnswers);
        for (const id of requestIds) localAnswers.delete(id);
        update.localAnswers = localAnswers;
      }
      return update;
    }),
  nudgeRequest: (requestId) => {
    const seq = ++lastNudgeSeq;
    set({ nudge: { requestId, seq } });
    setTimeout(() => get().clearNudge(seq), NUDGE_TTL_MS);
  },
  clearNudge: (seq) =>
    set((state) => (state.nudge?.seq === seq ? { nudge: null } : {})),
}));

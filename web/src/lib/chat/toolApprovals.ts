/**
 * The tool requests of a chat that wait on the user: approval requests and
 * the questions that the agent asks. Both read from a response's packets and
 * wait in the requests dock above the input bar; the step of the call that
 * asked shows its request's state in place.
 */
import { create } from "zustand";
import {
  Packet,
  PacketType,
  ToolApprovalRequest,
  ToolApprovalResolved,
  ToolQuestionRequest,
  ToolQuestionResolved,
} from "@/app/app/services/streamingModels";
import {
  getLatestMessageChain,
  type MessageTreeState,
} from "@/app/app/services/messageTree";
import { getMultiModelChildren } from "@/lib/timeline/chat/message/multiModel";
import type { Message } from "@/app/app/types";
import type { ApprovalDecisionResponse } from "@/lib/chat/types";
import { type CachedRead, readOnce } from "@/lib/chat/packetReads";
import {
  browserSwitchTarget,
  isOffer,
  readToolQuestions,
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
    const outcomes = new Map<string, ToolApprovalResolved["outcome"]>();
    for (const packet of packets) {
      if (packet.obj.type === PacketType.TOOL_APPROVAL_REQUEST) {
        entries.set(packet.obj.approval_id, {
          turnIndex: packet.placement.turn_index,
          tabIndex: packet.placement.tab_index ?? 0,
          subTurnIndex: packet.placement.sub_turn_index ?? null,
          request: packet.obj,
          outcome: null,
        });
      } else if (
        packet.obj.type === PacketType.TOOL_APPROVAL_RESOLVED &&
        OUTCOMES.has(packet.obj.outcome)
      ) {
        outcomes.set(packet.obj.approval_id, packet.obj.outcome);
      }
    }
    return {
      entries: Array.from(entries.values(), (entry) => ({
        ...entry,
        outcome: outcomes.get(entry.request.approval_id) ?? null,
      })),
    };
  });
}

/** Whether the response's packets hold an approval request or a question. */
export function asksUser(packets: Packet[]): boolean {
  return readToolRequests(packets).length > 0;
}

/** One approval request or question of a response, read from its packets. */
export type ToolRequestEntry = {
  /** The approval or question request ID. */
  id: string;
  turnIndex: number;
  /** The background agent that asks, or null for the response's own call. */
  agentName: string | null;
} & (
  | {
      kind: "approval";
      request: ToolApprovalRequest;
      /** Null until the resolution packet arrives. */
      outcome: ToolApprovalResolved["outcome"] | null;
    }
  | {
      /** "offer": a card that offers an app to connect or a browser to
       * switch to. It does not pause its response: only the requests dock
       * shows it. */
      kind: "question" | "offer";
      request: ToolQuestionRequest;
      outcome: ToolQuestionResolved["outcome"] | null;
    }
);

const requestReads = new WeakMap<Packet[], CachedRead<ToolRequestEntry[]>>();
const REQUEST_PACKETS: ReadonlySet<string> = new Set([
  ...APPROVAL_PACKETS,
  PacketType.TOOL_QUESTION_REQUEST,
  PacketType.TOOL_QUESTION_RESOLVED,
]);

/** The approval requests and questions of one response, approvals first,
 *  each in packet order. */
export function readToolRequests(packets: Packet[]): ToolRequestEntry[] {
  return readOnce(requestReads, packets, REQUEST_PACKETS, (packets) => [
    ...readToolApprovals(packets).entries.map(
      (entry): ToolRequestEntry => ({
        kind: "approval",
        id: entry.request.approval_id,
        turnIndex: entry.turnIndex,
        agentName: entry.request.agent_name,
        request: entry.request,
        outcome: entry.outcome,
      })
    ),
    ...readToolQuestions(packets).entries.map(
      (entry): ToolRequestEntry => ({
        kind: isOffer(entry.request) ? "offer" : "question",
        id: entry.request.question_request_id,
        turnIndex: entry.turnIndex,
        agentName: entry.request.agent_name,
        request: entry.request,
        outcome: entry.resolution?.outcome ?? null,
      })
    ),
  ]);
}

/** What this client learned of a request before its resolution arrives: the
 *  status of its approval decision, or of its answer. */
export type LocalDecision = LocalApprovalDecision | ToolQuestionStatus;

export interface LocalDecisions {
  localStatuses: ReadonlyMap<string, LocalApprovalDecision>;
  localAnswers: ReadonlyMap<string, ToolQuestionStatus>;
}

export const NO_LOCAL_DECISIONS: LocalDecisions = {
  localStatuses: new Map(),
  localAnswers: new Map(),
};

export function localDecision(
  local: LocalDecisions,
  entry: Pick<ToolRequestEntry, "kind" | "id">
): LocalDecision | undefined {
  return entry.kind === "approval"
    ? local.localStatuses.get(entry.id)
    : local.localAnswers.get(entry.id);
}

/** Why a call did not run: its approval request ended without approval. */
export type NotRunReason = "rejected" | "disabled" | "cancelled";

/**
 * Where a request is. "waiting": the user has to decide or answer.
 * "decided": this client decided or answered, and the resolution has not
 * arrived. "ended": the request is over; `notRun` says why its call did not
 * run, if it did not. Only the resolution packet ends a request; a local
 * rejection already shows that the call will not run.
 */
export type ToolRequestState =
  | { kind: "waiting" }
  | { kind: "decided" }
  | { kind: "ended"; notRun: NotRunReason | null };

const WAITING: ToolRequestState = { kind: "waiting" };
const DECIDED: ToolRequestState = { kind: "decided" };
const RAN: ToolRequestState = { kind: "ended", notRun: null };
const NOT_RUN = {
  rejected: { kind: "ended", notRun: "rejected" },
  disabled: { kind: "ended", notRun: "disabled" },
  cancelled: { kind: "ended", notRun: "cancelled" },
} as const satisfies Record<NotRunReason, ToolRequestState>;

export function toolRequestState(
  entry: Pick<ToolRequestEntry, "kind" | "outcome">,
  local: LocalDecision | undefined
): ToolRequestState {
  if (entry.kind !== "approval")
    return entry.outcome !== null
      ? RAN
      : local === undefined
        ? WAITING
        : DECIDED;
  switch (entry.outcome) {
    case null:
      return local === undefined
        ? WAITING
        : local === "rejected" || local === "disabled"
          ? NOT_RUN[local]
          : DECIDED;
    case "rejected":
    case "disabled":
    case "cancelled":
      return NOT_RUN[entry.outcome];
    default:
      return RAN;
  }
}

/**
 * What a step shows of the requests that its call made: what the call waits
 * for, or why it did not run. A background agent's request belongs to the
 * agent, not to the call that started it, so it does not show on the step.
 * A command's app request only answers that request: the command runs on.
 */
export type StepRequestState =
  | {
      kind: "approval";
      /** Every waiting approval request of the step, or the one decided. */
      requestIds: readonly string[];
      state: ApprovalState;
    }
  | { kind: "waiting"; awaits: "answer" }
  | { kind: "notRun"; reason: NotRunReason }
  | null;

/** Where the approval request of a step is: it waits, or the user approved
 *  it (once, for the chat or for the command) or rejected it. */
export type ApprovalState = "waiting" | "approved" | "rejected";

const APPROVED_OUTCOMES: ReadonlySet<string> = new Set<
  ToolApprovalResolved["outcome"]
>(["approved", "approved_for_chat", "approved_for_command"]);

export function stepRequestState(
  entries: readonly ToolRequestEntry[],
  states: ReadonlyMap<string, ToolRequestState>
): StepRequestState {
  let notRun: NotRunReason | null = null;
  // The step's latest decided approval request, if none waits.
  let decided: StepRequestState = null;
  for (const entry of entries) {
    if (entry.agentName !== null || entry.kind === "offer") continue;
    const state = states.get(entry.id);
    if (state?.kind === "waiting") {
      if (entry.kind !== "approval")
        return { kind: "waiting", awaits: "answer" };
      // The dock can show any of the step's waiting requests.
      const requestIds = entries
        .filter(
          (other) =>
            other.kind === "approval" &&
            other.agentName === null &&
            states.get(other.id)?.kind === "waiting"
        )
        .map((other) => other.id);
      return { kind: "approval", requestIds, state: "waiting" };
    }
    if (entry.kind !== "approval") continue;
    // Only a command's app request has a deadline. Its decision only answers
    // that request: the command runs on.
    if (entry.request.expires_at != null) continue;
    if (state?.kind === "ended" && state.notRun === "rejected") {
      decided = {
        kind: "approval",
        requestIds: [entry.id],
        state: "rejected",
      };
      continue;
    }
    // A decision this client made counts as approved until its resolution
    // says otherwise (a local rejection already ended the request), so the
    // step's waiting status can leave without a gap.
    if (
      state?.kind === "decided" ||
      (entry.outcome !== null && APPROVED_OUTCOMES.has(entry.outcome))
    ) {
      decided = {
        kind: "approval",
        requestIds: [entry.id],
        state: "approved",
      };
      continue;
    }
    if (state?.kind === "ended" && state.notRun !== null)
      notRun ??= state.notRun;
  }
  if (notRun !== null) return { kind: "notRun", reason: notRun };
  return decided;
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

/** A request that waits for the user, and the response that holds it. */
export type WaitingToolRequest = ToolRequestEntry & {
  response: Message;
  /** The response is one answer of a multi-model turn. */
  multiModel: boolean;
};

/**
 * Every approval request, question and app offer on the selected branch that
 * waits for the user, the replies' own and their background subagents',
 * oldest response first and by turn within a response. With no local decisions it
 * lists every request that the server has not resolved.
 */
export function readWaitingToolRequests(
  tree: MessageTreeState,
  local: LocalDecisions,
  chain = getLatestMessageChain(tree)
): WaitingToolRequest[] {
  return readToolRequestLists(tree, local, chain).waiting;
}

export function isExampleRequest(id: string): boolean {
  return id.startsWith("dev-");
}

// A gallery preview can fill an empty dock. It must never block the
// composer, count as a pending run, or hide a live request.
export function readToolRequestLists(
  tree: MessageTreeState,
  local: LocalDecisions,
  chain = getLatestMessageChain(tree)
) {
  const waiting: WaitingToolRequest[] = [];
  const examples: WaitingToolRequest[] = [];
  // A new offer of an app ends the app's open card, which an earlier
  // response can hold, so a question's resolution counts on any response.
  const resolvedQuestions = new Set<string>();
  function collect(response: Message, multiModel: boolean) {
    for (const { obj } of response.packets)
      if (obj.type === PacketType.TOOL_QUESTION_RESOLVED)
        resolvedQuestions.add(obj.question_request_id);
    const found = readToolRequests(response.packets).filter(
      (entry) =>
        (entry.kind !== "offer" ||
          !browserSwitchTarget(entry.request) ||
          response.nodeId === chain.at(-1)?.nodeId) &&
        toolRequestState(entry, localDecision(local, entry)).kind === "waiting"
    );
    // A stable sort keeps packet order within a turn.
    for (const entry of found.sort((a, b) => a.turnIndex - b.turnIndex)) {
      const item = { ...entry, response, multiModel };
      if (!isExampleRequest(entry.id)) waiting.push(item);
      else if (entry.kind !== "offer") examples.push(item);
    }
  }
  let multiModelQuestion: number | null = null;
  for (const message of chain) {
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
  const unresolved = (request: WaitingToolRequest) =>
    request.kind === "approval" || !resolvedQuestions.has(request.id);
  const live = waiting.filter(unresolved);
  return {
    waiting: live,
    dock: live.length ? live : examples.filter(unresolved),
  };
}

/**
 * What this client learned of its decision on an approval request before the
 * resolution arrives: approved, rejected, refused by the policy, or no longer
 * waiting (the server answered 409 or 404).
 */
export type LocalApprovalDecision =
  | "approved"
  | "rejected"
  | "disabled"
  | "closed";

/** What the server's answer to this client's decision says. */
export function decidedStatus(
  response: ApprovalDecisionResponse
): LocalApprovalDecision {
  if (response.decided_via === "POLICY") return "disabled";
  return response.decision === "REJECTED" ? "rejected" : "approved";
}

/** A question card's unsent answers: each question's chosen options and
 *  note, by question ID, and the page on screen. */
export interface ToolQuestionDraft {
  choices: ReadonlyMap<
    string,
    { optionLabels: readonly string[]; note: string }
  >;
  page: number;
}

function withoutKeys<V>(
  map: ReadonlyMap<string, V>,
  keys: readonly string[]
): ReadonlyMap<string, V> | null {
  if (!keys.some((key) => map.has(key))) return null;
  const next = new Map(map);
  for (const key of keys) next.delete(key);
  return next;
}

// A nudge whose card is not on screen is dropped instead of firing later.
const NUDGE_TTL_MS = 2000;
let lastNudgeSeq = 0;

interface ToolRequestUiState {
  /** Approval statuses this client learned before the resolution packets
   * arrive. */
  localStatuses: ReadonlyMap<string, LocalApprovalDecision>;
  /** Question statuses this client learned before the resolution packets
   * arrive. */
  localAnswers: ReadonlyMap<string, ToolQuestionStatus>;
  /** The card to bring into view, by approval or question request ID; `seq`
   * repeats the nudge for the same card. */
  nudge: { requestId: string; seq: number } | null;
  /** Records the status a decision produced until its resolution arrives. */
  recordStatus: (approvalId: string, status: LocalApprovalDecision) => void;
  /** Records the status an answer produced until its resolution arrives. */
  recordAnswer: (questionRequestId: string, status: ToolQuestionStatus) => void;
  /** Drops statuses that resolution packets now report. */
  forgetStatuses: (requestIds: string[]) => void;
  nudgeRequest: (requestId: string) => void;
  /** Called once the card handled the nudge, so a remount does not repeat it. */
  clearNudge: (seq: number) => void;
  /** The request whose card the dock shows, so its step shows it is the one
   *  in focus. */
  shownRequestId: string | null;
  setShownRequestId: (requestId: string | null) => void;
  /** Question cards' unsent answers, by question request ID, so a card that
   *  the dock swaps out keeps them when it comes back. */
  questionDrafts: ReadonlyMap<string, ToolQuestionDraft>;
  saveQuestionDraft: (
    questionRequestId: string,
    draft: ToolQuestionDraft
  ) => void;
  /** Question requests whose answers are being sent, so a card that the dock
   *  swaps out and back cannot send them again before the first send ends. */
  submittingQuestions: ReadonlySet<string>;
  setQuestionSubmitting: (
    questionRequestId: string,
    submitting: boolean
  ) => void;
  /** The error of each question request's last failed send, so a card that
   *  the dock swaps out and back still shows it. */
  questionErrors: ReadonlyMap<string, string>;
  setQuestionError: (questionRequestId: string, error: string | null) => void;
}

export const useToolRequestUi = create<ToolRequestUiState>()((set, get) => ({
  localStatuses: new Map(),
  localAnswers: new Map(),
  nudge: null,
  shownRequestId: null,
  setShownRequestId: (requestId) => set({ shownRequestId: requestId }),
  questionDrafts: new Map(),
  submittingQuestions: new Set(),
  setQuestionSubmitting: (questionRequestId, submitting) =>
    set((state) => {
      const next = new Set(state.submittingQuestions);
      if (submitting) next.add(questionRequestId);
      else next.delete(questionRequestId);
      return { submittingQuestions: next };
    }),
  questionErrors: new Map(),
  setQuestionError: (questionRequestId, error) =>
    set((state) => {
      if (error !== null) {
        return {
          questionErrors: new Map(state.questionErrors).set(
            questionRequestId,
            error
          ),
        };
      }
      const questionErrors = withoutKeys(state.questionErrors, [
        questionRequestId,
      ]);
      return questionErrors ? { questionErrors } : {};
    }),
  saveQuestionDraft: (questionRequestId, draft) =>
    set((state) => ({
      questionDrafts: new Map(state.questionDrafts).set(
        questionRequestId,
        draft
      ),
    })),
  recordStatus: (approvalId, status) =>
    set((state) => ({
      localStatuses: new Map(state.localStatuses).set(approvalId, status),
    })),
  recordAnswer: (questionRequestId, status) =>
    set((state) => ({
      localAnswers: new Map(state.localAnswers).set(questionRequestId, status),
      questionDrafts:
        withoutKeys(state.questionDrafts, [questionRequestId]) ??
        state.questionDrafts,
      questionErrors:
        withoutKeys(state.questionErrors, [questionRequestId]) ??
        state.questionErrors,
    })),
  forgetStatuses: (requestIds) =>
    set((state) => {
      const update: Partial<ToolRequestUiState> = {};
      const localStatuses = withoutKeys(state.localStatuses, requestIds);
      if (localStatuses) update.localStatuses = localStatuses;
      const localAnswers = withoutKeys(state.localAnswers, requestIds);
      if (localAnswers) update.localAnswers = localAnswers;
      const questionDrafts = withoutKeys(state.questionDrafts, requestIds);
      if (questionDrafts) update.questionDrafts = questionDrafts;
      const questionErrors = withoutKeys(state.questionErrors, requestIds);
      if (questionErrors) update.questionErrors = questionErrors;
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

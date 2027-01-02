"use client";

import {
  caretOnEdgeLine,
  setCursorToEnd,
  setCursorToStart,
} from "@/lib/contentEditable";

import {
  useKeptPageShown,
  useNavigation,
  useSearchParams,
} from "@opal/navigation";
import {
  type AnimationEvent,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  MENTION_TRIGGER,
  PLACEHOLDER_TRIGGER,
  filterMentionEntries,
  mentionKey,
} from "@/lib/chat/mentions";
import { MAX_MENTIONS_PER_MESSAGE } from "@/lib/chat/types";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { CaretText } from "@/lib/contentEditable";
import type {
  PickerEntry,
  PickerPlaceholder,
  PickerSections,
} from "@/lib/skills/picker";
import {
  useChatSkills,
  useEntryPicker,
  type UseEntryPickerResult,
} from "@/lib/skills/hooks";
import { getConfiguredSources } from "@/lib/connectors/utils";
import type { OnSubmitProps } from "@/hooks/useChatController";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import {
  PacketType,
  type ToolQuestionRequest,
} from "@/app/app/services/streamingModels";
import { needsCompactionCheck } from "@/lib/chat/contextCompaction";
import { loadCompactionMarks } from "@/lib/chat/pagedSession";
import { dropUnsavedChrome } from "@/lib/chat/browser/chromeChoice";
import { SWITCH_LABEL } from "@/lib/chat/toolQuestions";
import type {
  CurrentStreamInfo,
  SharedChatStatus,
  ToolQuestionAnswer,
} from "@onyx-ai/shared/api";
import { SUBMIT_MESSAGE_TYPES } from "@/lib/extension/constants";
import { useAvailableSources } from "@/lib/connectors/hooks";
import { useDocumentSets } from "@/lib/hooks/useDocumentSets";
import { useTags } from "@/lib/searchFilters/hooks";
import { normalizeSourceSelection } from "@/lib/searchFilters/utils";
import {
  flushToolOptions,
  type ToolConfigurationHandle,
} from "@/lib/tools/hooks";

import useSWR, { useSWRConfig } from "swr";
import { useTranslations } from "next-intl";
import { useShallow } from "zustand/react/shallow";
import { toast } from "@opal/layouts";
import { prefersReducedMotion } from "@opal/utils";
import {
  errorHandlingFetcher,
  errorHandlingFetchWith,
  fetchErrorDetail,
  FetchError,
  skipRetryOnAuthError,
} from "@/lib/fetcher";
import {
  followChatStream,
  followSharedChat,
  prepareSavedChat,
  refreshChatSession,
} from "@/lib/chat/settleChatSession";
import {
  readChatSessionStatus,
  waitForChatResponseEnd,
} from "@/lib/chat/sessionReadiness";
import { postChatApprovalDecision, postQuestionAnswers } from "@/lib/chat/svc";
import type { ApprovalSubmitDecision } from "@/lib/approvals/types";
import { agentRejection, requestMentions } from "@/lib/chat/mentions";
import type {
  ChatSessionQueue,
  ChatSessionStatus,
  ChatSubagents,
  ComposedMessage,
  Mention,
  PendingChatMessage,
} from "@/lib/chat/types";
import type { ChatSubagent } from "@onyx-ai/shared/api";
import {
  getLatestMessageChain,
  type MessageTreeState,
} from "@/app/app/services/messageTree";
import { terminalAgentWait } from "@/lib/timeline/chat/renderers/agent/agentTools";
import { getUnresolvedMultiModelTurn } from "@/lib/timeline/chat/message/multiModel";
import { messageRowId } from "@/lib/chat/rowIds";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  useChatSessionStore,
  useCurrentChatState,
  currentMessageHistory,
  useFromCurrentMessages,
  useIsFetchingChatMessages,
} from "@/app/app/stores/useChatSessionStore";
import {
  type ChatArtifactFile,
  chatPublishedFiles,
  type LoadedPublishedFiles,
  parseArtifactLink,
} from "@/lib/chat/publishedFiles";
import {
  type AwaitingUser,
  decidedStatus,
  type LocalDecisions,
  localDecision,
  NO_LOCAL_DECISIONS,
  readToolRequests,
  readWaitingToolRequests,
  readToolRequestLists,
  isExampleRequest,
  stepRequestState,
  type ToolRequestEntry,
  type ToolRequestState,
  toolRequestState,
  useToolRequestUi,
  type WaitingToolRequest,
} from "@/lib/chat/toolApprovals";
import type {
  Packet,
  PublishedFile,
  StreamCursor,
} from "@/app/app/services/streamingModels";
import { processRawChatHistory } from "@/app/app/services/lib";
import { handleSSEStream } from "@/lib/search/streamingUtils";
import { SharedChatContext } from "@/lib/chat/sharedChat";
import { isLiveSubagent, SubagentPathContext } from "@/lib/chat/subagents";
import {
  APPROVAL_PENDING_ERROR_CODE,
  type BackendChatSession,
  type BackendMessage,
  type ChatSession,
  type ChatStream,
  type Message,
} from "@/app/app/types";
import {
  exportChatSession,
  type ChatExportFormat,
} from "@/lib/chat/exportChatSession";
import { UNNAMED_CHAT } from "@/lib/constants";
import type { DropdownAction } from "@opal/components";
import { SvgChevronLeft, SvgDownload, SvgFileText, SvgHash } from "@opal/icons";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { runStatus } from "@/lib/timeline/chat/transformers";
import type { StepNote, TimelineEntryStatus } from "@/lib/timeline/types";
import type { IconFunctionComponent } from "@opal/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import {
  type ChatRunStatus,
  endedRunStatus,
  isWorking,
  liveRunStatus,
  useUnseenRuns,
} from "@/lib/chat/runStatus";

const EMPTY_PENDING_MESSAGES: PendingChatMessage[] = [];
const SERVER_WORK_POLL_MS = 2000;

/** The response new input continues. Without a saved ID the server targets the running one. */
function pendingInputTarget(tree: MessageTreeState | undefined) {
  if (!tree) return { needsResponseSelection: false, targetResponseId: null };
  const history = getLatestMessageChain(tree);
  const needsResponseSelection = Boolean(
    getUnresolvedMultiModelTurn(history, tree)
  );
  const latest = history.at(-1);
  return {
    needsResponseSelection,
    targetResponseId:
      latest?.type === "assistant" &&
      latest.messageId != null &&
      latest.messageId > 0 &&
      !needsResponseSelection
        ? latest.messageId
        : null,
  };
}

/** Whether the server refused input because the chat waits for the user:
 * a tool approval or answers to questions. */
function isApprovalPendingError(error: unknown): boolean {
  return (
    error instanceof FetchError &&
    error.info?.error_code === APPROVAL_PENDING_ERROR_CODE
  );
}

/**
 * The state of each request, keyed by request ID. It reads only these
 * requests' local decisions, so decisions on other requests do not re-render
 * the caller. Keep `entries` the same array while they stay the same.
 */
export function useToolRequestStates(
  entries: readonly ToolRequestEntry[]
): ReadonlyMap<string, ToolRequestState> {
  const locals = useToolRequestUi(
    useShallow((state) => entries.map((entry) => localDecision(state, entry)))
  );
  return useMemo(
    () =>
      new Map(
        entries.map((entry, index) => [
          entry.id,
          toolRequestState(entry, locals[index]),
        ])
      ),
    [entries, locals]
  );
}

// The requests of the chat on screen, read once per change of its tree or of
// this client's decisions, for every reader.
let lastWaiting: {
  tree: MessageTreeState;
  local: LocalDecisions;
  requests: ReturnType<typeof readToolRequestLists>;
} | null = null;
const NO_REQUESTS: WaitingToolRequest[] = [];

/** Every request on the selected branch that waits for the user, oldest
 *  response first. The dock, the activity panel, the composer's answers and
 *  the jump-to-latest reason share one read. */
export function useWaitingToolRequests(
  view: "waiting" | "dock" = "waiting"
): WaitingToolRequest[] {
  const local = useToolRequestUi(
    useShallow((state) => ({
      localStatuses: state.localStatuses,
      localAnswers: state.localAnswers,
    }))
  );
  // Inside the selector, so a chat with nothing to decide, which is most of
  // them, does not render its readers on each flush of a streamed answer.
  return useChatSessionStore((state) => {
    const tree = state.sessions.get(state.currentSessionId ?? "")?.messageTree;
    if (!tree) return NO_REQUESTS;
    if (
      lastWaiting?.tree !== tree ||
      lastWaiting.local.localStatuses !== local.localStatuses ||
      lastWaiting.local.localAnswers !== local.localAnswers
    )
      lastWaiting = {
        tree,
        local,
        requests: readToolRequestLists(tree, local),
      };
    const requests = lastWaiting.requests[view];
    return requests.length > 0 ? requests : NO_REQUESTS;
  });
}

/**
 * Calls `onArrived` with the first of `requests` that was not in the list
 * before. The requests that the chat's load brings are not new, also when
 * they arrive after the caller mounts.
 */
export function useOnToolRequestArrived(
  requests: readonly WaitingToolRequest[],
  onArrived: (request: WaitingToolRequest) => void
): void {
  const loading = useIsFetchingChatMessages();
  const idsKey = requests.map((request) => request.id).join(" ");
  const known = useRef<ReadonlySet<string>>(
    new Set(requests.map((request) => request.id))
  );
  const onArrivedRef = useRef(onArrived);
  useLayoutEffect(() => {
    onArrivedRef.current = onArrived;
  });
  useEffect(() => {
    if (!loading) known.current = new Set(idsKey ? idsKey.split(" ") : []);
  }, [loading]);
  useEffect(() => {
    const arrived = loading
      ? undefined
      : requests.find((request) => !known.current.has(request.id));
    known.current = new Set(idsKey ? idsKey.split(" ") : []);
    if (arrived !== undefined) onArrivedRef.current(arrived);
  }, [idsKey]);
}

/** How a step shows: its status, and what its request waits for or why its
 *  call did not run, with the call's name as the request names it. */
export interface StepPresentation {
  status: TimelineEntryStatus;
  note?: StepNote;
  neutralTitle?: string;
}

/** The viewer reads a chat that they do not own (`SharedChatContext`). */
export function useIsSharedChat(): boolean {
  return useContext(SharedChatContext);
}

/**
 * How each step of a run shows. A step whose request waits has the status
 * `waiting`; a call whose approval did not pass stopped. Either way its note
 * says so and its title is the call's name, as the dock's card names it.
 * Every other step shows its run status. Keep `steps` the same array while
 * they stay the same.
 */
export function useStepPresentations<S extends { packets: Packet[] }>(
  steps: readonly S[],
  stopPacketSeen: boolean,
  userStopped: boolean
): (StepPresentation & { step: S })[] {
  const tRequest = useTranslations("chat.messages.timeline.request");
  const tApproval = useTranslations("common.approvalCard");
  const viewerDecides = !useIsSharedChat();
  const stepRequests = useMemo(
    () => steps.map((step) => readToolRequests(step.packets)),
    [steps]
  );
  const requests = useMemo(() => stepRequests.flat(), [stepRequests]);
  const states = useToolRequestStates(requests);
  return useMemo(
    () =>
      steps.map((step, index): StepPresentation & { step: S } => {
        const status = runStatus(step.packets, stopPacketSeen, userStopped);
        const entries = stepRequests[index] ?? [];
        const request = stepRequestState(entries, states);
        if (request === null) return { step, status };
        const asked = entries.find(
          (entry) => entry.kind === "approval" && entry.agentName === null
        );
        const neutralTitle =
          asked?.kind !== "approval"
            ? undefined
            : asked.request.app_name
              ? tApproval("headline.singleAction", {
                  action: stripBidiControls(asked.request.display_name),
                  app: stripBidiControls(asked.request.app_name),
                })
              : stripBidiControls(asked.request.display_name);
        if (request.kind === "notRun")
          return {
            step,
            status: "stopped",
            note: tRequest(`notRun.${request.reason}`),
            neutralTitle,
          };
        if (request.kind === "approval") {
          const note: StepNote = {
            kind: "approval",
            requestIds: request.requestIds,
            state: request.state,
            owner: !viewerDecides,
          };
          if (request.state === "waiting")
            return { step, status: "waiting", note, neutralTitle };
          if (request.state === "rejected")
            return { step, status: "stopped", note, neutralTitle };
          // An approved call runs on: its step keeps its run status.
          return { step, status, note };
        }
        return {
          step,
          status: "waiting",
          note: tRequest(
            viewerDecides ? "waitingForAnswer" : "waitingForOwnerAnswer"
          ),
          neutralTitle,
        };
      }),
    [
      steps,
      stepRequests,
      states,
      stopPacketSeen,
      userStopped,
      viewerDecides,
      tRequest,
      tApproval,
    ]
  );
}

/**
 * What the reply's own requests wait for, for its timeline header, if
 * anything. A background agent's request does not make the reply wait. Once
 * a resolution arrives, this client's local decision on the request is
 * dropped.
 */
export function useAwaitingUser(rawPackets: Packet[]): AwaitingUser | null {
  const entries = readToolRequests(rawPackets);
  const states = useToolRequestStates(entries);
  const viewerDecides = !useIsSharedChat();
  const resolvedIds = entries
    .filter((entry) => entry.outcome !== null)
    .map((entry) => entry.id)
    .join(" ");
  useEffect(() => {
    if (resolvedIds)
      useToolRequestUi.getState().forgetStatuses(resolvedIds.split(" "));
  }, [resolvedIds]);
  const waits = stepRequestState(entries, states);
  if (waits?.kind === "approval" && waits.state === "waiting")
    return viewerDecides ? "approval" : "ownerApproval";
  if (waits?.kind === "waiting")
    return viewerDecides ? "answer" : "ownerAnswer";
  return null;
}

/**
 * Brings a waiting card into view and shakes it when a blocked send points
 * the user at it. Clearing the nudge keeps a remounted card from repeating
 * it.
 */
export function useNudgedCard(requestId: string) {
  const nudge = useToolRequestUi((state) =>
    state.nudge?.requestId === requestId ? state.nudge.seq : null
  );
  const ref = useRef<HTMLDivElement>(null);
  const [shaking, setShaking] = useState(false);
  useEffect(() => {
    if (nudge === null) return;
    useToolRequestUi.getState().clearNudge(nudge);
    ref.current?.scrollIntoView({
      behavior: prefersReducedMotion() ? "auto" : "smooth",
      block: "center",
    });
    setShaking(false);
    requestAnimationFrame(() => setShaking(true));
  }, [nudge]);
  return {
    ref,
    shaking,
    onAnimationEnd: (event: AnimationEvent<HTMLDivElement>) => {
      if (event.target === event.currentTarget) setShaking(false);
    },
  };
}

/**
 * Shows why the server refused input: a reply waits for a tool approval or
 * for answers to its questions. Callers keep the draft. The reply's first
 * waiting card, of `kind` when given, comes into view. An idle chat that
 * shows no such card loads the server's cards; a busy chat gets them from
 * its reader or its settlement.
 */
export function useShowPendingRequest(): (
  kind?: WaitingToolRequest["kind"]
) => void {
  const t = useTranslations("chat.input");
  const tReadiness = useTranslations("chat.readiness");
  return useCallback(
    (kind) => {
      const { currentSessionId, sessions } = useChatSessionStore.getState();
      const session = currentSessionId ? sessions.get(currentSessionId) : null;
      // A background subagent's request does not block input.
      const waiting = session
        ? readWaitingToolRequests(
            session.messageTree,
            useToolRequestUi.getState()
          ).filter((item) => item.agentName === null)
        : [];
      const approval =
        kind === "question"
          ? undefined
          : waiting.find((item) => item.kind === "approval");
      const question =
        kind === "approval"
          ? undefined
          : waiting.find((item) => item.kind === "question");
      toast.warning(
        t(
          approval
            ? "pendingToolApproval.toast"
            : question
              ? "pendingToolQuestion.toast"
              : "pendingUserInput.toast"
        )
      );
      if (!currentSessionId || !session) return;
      const requestId = approval?.id ?? question?.id;
      if (requestId) useToolRequestUi.getState().nudgeRequest(requestId);
      else if (session.chatState === "input")
        void refreshChatSession(currentSessionId, tReadiness("checkFailed"));
    },
    [t, tReadiness]
  );
}

/**
 * Follows the response that the user's approval decision or answer
 * continues.
 *
 * `continued` follows the stream that the server names as the continuation.
 * Without one, the response continues in a later turn or in a live reader,
 * or an agent continues in the background: a status read hands the chat to
 * its status subscriber, which follows server turns until the chat is idle
 * and then loads the saved session. Incognito does not follow server turns
 * from its status: it waits for the next stream and follows it when it
 * writes its answers. A continuation that already ended is read from the
 * saved answer through a refresh.
 *
 * `refused` handles a 409 or 404: the request was resolved elsewhere. It
 * says so, then follows the continuation that another decision or answer
 * can have started, or else loads the saved session once, so the request
 * leaves the dock and its step shows how it ended.
 */
export function useFollowUserInput() {
  const tReadiness = useTranslations("chat.readiness");
  const tRequests = useTranslations("chat.requestsDock");
  const { mutate } = useSWRConfig();
  return useMemo(() => {
    const checkFailed = tReadiness("checkFailed");
    return {
      continued: async (
        sessionId: string,
        continuation: CurrentStreamInfo | null | undefined
      ) => {
        if (continuation) {
          followChatStream(
            sessionId,
            {
              stream_id: continuation.stream_id,
              response_ids: continuation.response_ids ?? [],
            },
            checkFailed
          );
          return;
        }
        if (
          !useChatSessionStore.getState().sessions.get(sessionId)?.incognito
        ) {
          void mutate(SWR_KEYS.chatSessionStatus(sessionId));
          return;
        }
        const next = await waitForChatResponseEnd(sessionId);
        if (next) followChatStream(sessionId, next, checkFailed);
        else await refreshChatSession(sessionId, checkFailed);
      },
      refused: async (sessionId: string) => {
        toast.info(tRequests("resolvedElsewhere.toast"));
        const status = await readChatSessionStatus(sessionId);
        if (status.is_processing && status.current_stream)
          followChatStream(sessionId, status.current_stream, checkFailed);
        else await refreshChatSession(sessionId, checkFailed);
      },
    };
  }, [tReadiness, tRequests, mutate]);
}

/** Whether the request no longer waits: the server answers 409 or 404. */
export function isClosedRequestError(error: unknown): boolean {
  return (
    error instanceof FetchError &&
    (error.status === 409 || error.status === 404)
  );
}

/**
 * Sends this user's decision on an approval request and follows the response
 * that it continues. The decided status shows until the resolution packet
 * confirms it; a request that no longer waits shows as closed.
 */
export function useToolApprovalDecision(
  approvalId: string
): (decision: ApprovalSubmitDecision) => Promise<void> {
  const follow = useFollowUserInput();
  return useCallback(
    async (decision: ApprovalSubmitDecision) => {
      if (isExampleRequest(approvalId)) return;
      const { recordStatus } = useToolRequestUi.getState();
      const sessionId = useChatSessionStore.getState().currentSessionId;
      let continuation: ChatStream | null;
      try {
        const response = await postChatApprovalDecision(approvalId, decision);
        recordStatus(approvalId, decidedStatus(response));
        continuation = response.continuation;
      } catch (cause) {
        if (!isClosedRequestError(cause)) throw cause;
        recordStatus(approvalId, "closed");
        if (sessionId !== null) await follow.refused(sessionId);
        return;
      }
      if (sessionId !== null) await follow.continued(sessionId, continuation);
    },
    [approvalId, follow]
  );
}

/** Sends a card's answers to a question request and follows the response
 * that they continue. A request that no longer waits shows as closed. */
export function useToolQuestionAnswers(questionRequestId: string) {
  const follow = useFollowUserInput();
  const t = useTranslations("chat.messages.toolQuestion");
  const submitting = useToolRequestUi((state) =>
    state.submittingQuestions.has(questionRequestId)
  );
  const error = useToolRequestUi(
    (state) => state.questionErrors.get(questionRequestId) ?? null
  );

  async function post(answers: ToolQuestionAnswer[] | "decline") {
    const { recordAnswer } = useToolRequestUi.getState();
    const sessionId = useChatSessionStore.getState().currentSessionId;
    let continuation: CurrentStreamInfo | null | undefined;
    try {
      const response = await postQuestionAnswers(
        questionRequestId,
        answers === "decline" ? { decline: true } : { answers }
      );
      continuation = response.continuation;
      recordAnswer(
        questionRequestId,
        answers === "decline"
          ? { kind: "declined" }
          : { kind: "answered", answers, message: null }
      );
    } catch (cause) {
      if (!isClosedRequestError(cause)) throw cause;
      recordAnswer(questionRequestId, { kind: "closed" });
      if (sessionId !== null) await follow.refused(sessionId);
      return "closed";
    }
    if (sessionId !== null) await follow.continued(sessionId, continuation);
    return "answered";
  }

  // The dock can unmount and restore the card while its answer is in flight.
  async function sendAnswers(answers: ToolQuestionAnswer[] | "decline") {
    const ui = useToolRequestUi.getState();
    if (isExampleRequest(questionRequestId)) return;
    if (ui.submittingQuestions.has(questionRequestId)) return;
    ui.setQuestionSubmitting(questionRequestId, true);
    ui.setQuestionError(questionRequestId, null);
    try {
      return await post(answers);
    } catch (cause) {
      console.error("Failed to submit answers:", cause);
      ui.setQuestionError(
        questionRequestId,
        fetchErrorDetail(cause) ?? t("submitError")
      );
      return "failed";
    } finally {
      ui.setQuestionSubmitting(questionRequestId, false);
    }
  }
  return { submitting, error, sendAnswers };
}

export function useOffer(request: ToolQuestionRequest, requester?: string) {
  const tCard = useTranslations("common.approvalCard");
  const { mutate } = useSWRConfig();
  const { sendAnswers, submitting, error } = useToolQuestionAnswers(
    request.question_request_id
  );
  async function answer(label: string) {
    const question = request.questions[0];
    if (!question) return;
    const sessionId = useChatSessionStore.getState().currentSessionId;
    const result = await sendAnswers([
      {
        question_id: question.id,
        option_labels: [label],
        user_note: null,
      },
    ]);
    const target = question.browser_switch;
    if (
      result === "answered" &&
      sessionId &&
      target &&
      label === SWITCH_LABEL
    ) {
      // A failed preference save must not undo the switch on the next send.
      dropUnsavedChrome(sessionId, target === "chrome" ? "sandbox" : "chrome");
      void mutate(SWR_KEYS.chatChromeBrowser(sessionId));
    }
  }

  return {
    request,
    submitting,
    error,
    answer,
    requester: stripBidiControls(requester ?? tCard("defaultRequester")),
  };
}

/**
 * The questions of the replies' own runs on the selected branch that wait for
 * the user's answer, by request ID, oldest first. A typed message goes to the
 * first; a background subagent's questions take answers only on their cards. The server's
 * response names the questions that the message answered; the other
 * questions still wait.
 * They wait also while a foreground part of their response still runs.
 */
export function useWaitingQuestionIds(): string[] {
  const waiting = useWaitingToolRequests();
  // A background subagent's questions take answers only on their cards.
  const ids = waiting
    .filter((item) => item.kind === "question" && item.agentName === null)
    .map((item) => item.id)
    .join(" ");
  // A string key keeps the same list while the tree streams.
  return useMemo(() => (ids ? ids.split(" ") : []), [ids]);
}

/**
 * Whether the open chat shows messages, and the message that anchors its
 * scroll: the second-to-last one, which is the last user message before the
 * current response.
 */
export function useTurnAnchor() {
  return useFromCurrentMessages((history) => {
    const anchor = history.at(-2) ?? history[0];
    return {
      hasMessages: history.length > 0,
      anchorNodeId: anchor?.nodeId,
      // The row keeps the id it was first shown with (see messageRowId).
      anchorSelector: anchor ? `#${messageRowId(anchor)}` : undefined,
    };
  });
}

export type JumpToLatestReason = "approval" | "question" | "newAnswer";

/** Changes when the shown chat gets a message or its last one gets output. */
function shownContentKey(history: Message[]): string {
  const visiblePackets =
    history.at(-1)?.packets.filter(({ obj }) => obj.type !== PacketType.STOP)
      .length ?? 0;
  return `${history.length}:${visiblePackets}`;
}

/**
 * Why the user should return to the end of the chat while the
 * scroll-to-bottom button shows (`visible`): an approval or a question
 * waits, or a run that went on after the button appeared has ended with new
 * output. Output that only loads, such as an opened chat's history, is not
 * new.
 */
export function useJumpToLatestReason(
  visible: boolean
): JumpToLatestReason | null {
  const chatState = useCurrentChatState();
  const waiting = useWaitingToolRequests();
  const approvalWaits = waiting.some((item) => item.kind === "approval");
  const questionWaits = waiting.some((item) => item.kind === "question");
  const sessionId = useChatSessionStore((state) => state.currentSessionId);
  const running = chatState === "loading" || chatState === "streaming";
  // The content when the button last appeared or went away, and whether a
  // run went on since.
  const [seen, setSeen] = useState(() => ({
    visible,
    sessionId,
    contentKey: shownContentKey(currentMessageHistory()),
    ran: false,
  }));
  // The key changes with each packet, so only the comparison is subscribed.
  const hasNewContent = useFromCurrentMessages(
    (history) => visible && shownContentKey(history) !== seen.contentKey
  );
  if (seen.visible !== visible || seen.sessionId !== sessionId)
    setSeen({
      visible,
      sessionId,
      contentKey: shownContentKey(currentMessageHistory()),
      ran: false,
    });
  else if (visible && running && !seen.ran) setSeen({ ...seen, ran: true });

  if (!visible) return null;
  if (approvalWaits) return "approval";
  if (questionWaits) return "question";
  if (chatState === "input" && seen.ran && hasNewContent) return "newAnswer";
  return null;
}

/**
 * Sends text that the user typed as the answer to the first waiting
 * question, and follows the response that it continues. The questions that
 * the server says the text answered show as answered until their resolution
 * arrives. Resolves to false when the server did not take the text, so the
 * caller keeps it as a draft.
 */
export function useAnswerWithMessage(): (
  questionRequestIds: string[],
  message: string
) => Promise<boolean> {
  const t = useTranslations("chat.messages.toolQuestion");
  const showPendingRequest = useShowPendingRequest();
  const follow = useFollowUserInput();
  return useCallback(
    async (questionRequestIds, message) => {
      const sessionId = useChatSessionStore.getState().currentSessionId;
      const [first] = questionRequestIds;
      if (sessionId === null || first === undefined) return false;
      const { recordAnswer } = useToolRequestUi.getState();
      try {
        const response = await postQuestionAnswers(first, { message });
        for (const id of response.answered_question_request_ids)
          recordAnswer(id, { kind: "answered", answers: null, message });
        void follow.continued(sessionId, response.continuation);
        return true;
      } catch (cause) {
        if (isApprovalPendingError(cause)) {
          showPendingRequest("approval");
        } else if (isClosedRequestError(cause)) {
          recordAnswer(first, { kind: "closed" });
          void follow.refused(sessionId);
        } else {
          toast.error(fetchErrorDetail(cause) ?? t("submitError"));
        }
        return false;
      }
    },
    [t, showPendingRequest, follow]
  );
}

/**
 * How often a chat's status reloads. It polls while a reply streams, which
 * can start agents, and while a shown request waits: another tab or client
 * can decide it and continue the response there. Pending input and
 * background work can start a turn this client did not send; a decided agent
 * request counts as background work until its agent settles.
 */
function statusPollInterval(
  current: ChatSessionStatus | undefined,
  streaming: boolean,
  awaitingContinuation: boolean
): number {
  return streaming ||
    awaitingContinuation ||
    current?.is_processing ||
    current?.has_startable_input ||
    current?.has_active_subagents
    ? SERVER_WORK_POLL_MS
    : 0;
}

/**
 * A chat's status, which every reader of it loads through this hook so that
 * all poll by one rule, `statusPollInterval`. Pass a null `sessionId` to load
 * nothing.
 */
export function useChatSessionStatus(sessionId: string | null) {
  // During streaming the tree changes every frame. Only inspect idle trees.
  const { streaming, idleTree } = useChatSessionStore(
    useShallow((state) => {
      const session = sessionId ? state.sessions.get(sessionId) : undefined;
      return {
        streaming: session !== undefined && session.chatState !== "input",
        idleTree:
          session?.chatState === "input" ? session.messageTree : undefined,
      };
    })
  );
  const { awaitingContinuation, suspendedResponseId } = useMemo(() => {
    if (!idleTree) return { awaitingContinuation: false };
    const chain = getLatestMessageChain(idleTree);
    const latest = chain.at(-1);
    const suspended = latest?.responseStatus === "suspended";
    return {
      awaitingContinuation:
        suspended ||
        // An offer does not pause its response.
        readWaitingToolRequests(idleTree, NO_LOCAL_DECISIONS, chain).some(
          (item) => item.kind !== "offer"
        ),
      suspendedResponseId: suspended ? latest.messageId : undefined,
    };
  }, [idleTree]);
  const key = sessionId ? SWR_KEYS.chatSessionStatus(sessionId) : null;
  // The current status, for the interval below. SWR restarts its poll timer
  // each time `refreshInterval` changes, so the interval is a number that
  // changes only when the rule's answer does, not a new function per render.
  // It has the fetcher too: SWR sends a key's focus and mutate reloads to one
  // of its subscribers only.
  const { data: cached } = useSWR<ChatSessionStatus, Error>(
    key,
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
  const { data, mutate } = useSWR<ChatSessionStatus, Error>(
    key,
    errorHandlingFetcher,
    {
      refreshInterval: statusPollInterval(
        cached,
        streaming,
        awaitingContinuation
      ),
      onErrorRetry: skipRetryOnAuthError,
    }
  );
  return { data, mutate, suspendedResponseId };
}

/** When each chat last got its saved state: the end of a load or of a
 * streamed response, a saved page applied while the chat is idle, or a
 * successful compaction check. Local changes, such as feedback or a branch
 * selection, do not count. It lives as long as the page, for every chat. */
const compactionFreshAt = new Map<string, number>();
let trackingCompactionFreshness = false;

function trackCompactionFreshness(): void {
  if (trackingCompactionFreshness) return;
  trackingCompactionFreshness = true;
  useChatSessionStore.subscribe((state, previous) => {
    for (const [id, session] of state.sessions) {
      if (session.chatState !== "input" || session.historyLoad) continue;
      const before = previous.sessions.get(id);
      if (
        before?.chatState !== "input" ||
        before.historyLoad ||
        before.savedStateAt !== session.savedStateAt
      )
        compactionFreshAt.set(id, Date.now());
    }
  });
}

/**
 * An idle chat left open in a tab can compact in the background, a few
 * minutes after its latest response. When the tab shows again or the window
 * takes focus, the shown chat loads its latest page to find the compaction,
 * so its marks show without a reload. No timer runs.
 */
export function useCompactionCheckOnReturn(enabled: boolean): void {
  useEffect(() => {
    if (!enabled) return;
    trackCompactionFreshness();
    const freshAt = compactionFreshAt;
    const check = () => {
      if (document.visibilityState !== "visible") return;
      const { currentSessionId, sessions } = useChatSessionStore.getState();
      const session = currentSessionId
        ? sessions.get(currentSessionId)
        : undefined;
      if (
        !currentSessionId ||
        !session ||
        session.incognito ||
        session.chatState !== "input" ||
        session.historyLoad
      )
        return;
      const now = Date.now();
      if (
        !needsCompactionCheck(
          getLatestMessageChain(session.messageTree),
          now,
          freshAt.get(currentSessionId) ?? null
        )
      )
        return;
      freshAt.set(currentSessionId, now);
      void loadCompactionMarks(currentSessionId).then((loaded) => {
        if (loaded) freshAt.set(currentSessionId, Date.now());
      });
    };
    document.addEventListener("visibilitychange", check);
    window.addEventListener("focus", check);
    return () => {
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("focus", check);
    };
  }, [enabled]);
}

/**
 * Server-owned pending messages and background activity of the current chat.
 * Mount once per chat surface; the composer only renders the result.
 * `onMessageSaved` runs once the server saves a submitted message.
 */
export function useChatSessionQueue(
  enabled: boolean,
  onMessageSaved?: () => void
): ChatSessionQueue {
  const t = useTranslations("chat.input.pendingMessages");
  const tAgentMention = useTranslations("chat.agentMention");
  const tReadiness = useTranslations("chat.readiness");
  // Primitives only: the message tree changes on every streamed frame.
  const {
    sessionId,
    idle,
    incognito,
    needsResponseSelection,
    loadedApprovalsVersion,
  } = useChatSessionStore(
    useShallow((state) => {
      const session = state.currentSessionId
        ? state.sessions.get(state.currentSessionId)
        : undefined;
      const target = pendingInputTarget(session?.messageTree);
      return {
        sessionId: state.currentSessionId,
        idle: session?.chatState === "input" && !session.historyLoad,
        incognito: session?.incognito ?? false,
        needsResponseSelection: target.needsResponseSelection,
        loadedApprovalsVersion: session?.approvalsVersion,
      };
    })
  );
  const pendingKey =
    enabled && sessionId ? SWR_KEYS.pendingChatMessages(sessionId) : null;
  // An incognito chat has no server queue, but its background agents' requests
  // still arrive through its status.
  const statusSessionId = enabled || incognito ? sessionId : null;

  const { mutate } = useSWRConfig();
  const { data: messages, error } = useSWR<PendingChatMessage[], Error>(
    pendingKey,
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
  const { data: status, suspendedResponseId } =
    useChatSessionStatus(statusSessionId);

  // An idle chat can miss work started elsewhere. Before its first load a
  // new chat has the empty approvals version, so a clean send keeps its tree.
  const checkFailed = tReadiness("checkFailed");
  useEffect(() => {
    if (!sessionId || !status || !idle) return;
    const session = useChatSessionStore.getState().sessions.get(sessionId);
    if (!session) return;
    // A continuation can finish between polls without changing the
    // response ID or the approvals version.
    const finishedContinuation =
      status.latest_response_id === suspendedResponseId &&
      status.latest_response_status != null &&
      status.latest_response_status !== "suspended" &&
      status.latest_response_status !== "running";
    if (
      finishedContinuation ||
      status.is_processing ||
      status.approvals_version !== (loadedApprovalsVersion ?? "") ||
      (status.latest_response_id !== null &&
        !getLatestMessageChain(session.messageTree).some(
          (message) => message.messageId === status.latest_response_id
        ))
    )
      void refreshChatSession(sessionId, checkFailed);
  }, [
    sessionId,
    status,
    idle,
    loadedApprovalsVersion,
    suspendedResponseId,
    checkFailed,
  ]);

  // Every turn saves a new response, so a new latest response means a turn
  // may have taken pending input, whoever started it and whether or not this
  // browser read its stream.
  const latestResponseId = status?.latest_response_id;
  const seenResponse = useRef<{
    sessionId: string | null;
    responseId: number | null | undefined;
  }>({ sessionId, responseId: latestResponseId });
  useEffect(() => {
    const previous = seenResponse.current;
    seenResponse.current = { sessionId, responseId: latestResponseId };
    if (
      pendingKey &&
      previous.sessionId === sessionId &&
      previous.responseId !== undefined &&
      latestResponseId !== undefined &&
      latestResponseId !== previous.responseId
    )
      void mutate(pendingKey);
  }, [sessionId, latestResponseId, pendingKey, mutate]);

  // One request per chat at a time. The composer keeps new input until it ends.
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const busy = busyKey !== null && busyKey === pendingKey;
  const showPendingRequest = useShowPendingRequest();

  return useMemo(() => {
    function toastPendingFailure(error: unknown, fallback: string) {
      if (isApprovalPendingError(error)) {
        showPendingRequest();
        return;
      }
      toast.error(
        error instanceof FetchError && error.status === 409
          ? t("alreadyAccepted")
          : (fetchErrorDetail(error) ?? fallback)
      );
    }

    // Writes after an await target the chat that made the request.
    async function request<T>(
      action: (key: string) => Promise<T>
    ): Promise<T | null> {
      const key = pendingKey;
      const status = statusSessionId
        ? SWR_KEYS.chatSessionStatus(statusSessionId)
        : null;
      if (!key || !status || busy) return null;
      setBusyKey(key);
      try {
        return await action(key);
      } finally {
        setBusyKey((current) => (current === key ? null : current));
        // A write can make input startable, and only a fresh status polls for
        // the turn that takes it.
        void mutate(status);
      }
    }

    return {
      enabled,
      messages: messages ?? EMPTY_PENDING_MESSAGES,
      error: error ? t("loadFailed") : null,
      busy,
      needsResponseSelection,
      submit: async ({ message, mentions }, delivery, turn) =>
        (await request(async (key) => {
          const session = sessionId
            ? useChatSessionStore.getState().sessions.get(sessionId)
            : undefined;
          if (sessionId) await flushToolOptions(sessionId);
          try {
            const accepted = await errorHandlingFetchWith<PendingChatMessage>(
              key,
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  message,
                  delivery,
                  target_response_id: pendingInputTarget(session?.messageTree)
                    .targetResponseId,
                  llm_override: turn.llmOverride,
                  mentions: requestMentions(mentions),
                }),
              }
            );
            // Revalidates after the write, since a turn can consume it at once.
            // A read during the write can already hold the message.
            void mutate<PendingChatMessage[]>(key, (current = []) =>
              current.some((message) => message.id === accepted.id)
                ? current.map((message) =>
                    message.id === accepted.id ? accepted : message
                  )
                : [...current, accepted]
            );
            onMessageSaved?.();
            return true;
          } catch (failure) {
            const rejection =
              failure instanceof FetchError &&
              agentRejection(failure.info?.error_code);
            if (isApprovalPendingError(failure)) showPendingRequest();
            else if (rejection) toast.error(tAgentMention(rejection));
            else toast.error(fetchErrorDetail(failure) ?? t("submitFailed"));
            return false;
          }
        })) ?? false,
      withdraw: (id) =>
        request(async (key) => {
          try {
            const withdrawn = await errorHandlingFetchWith<PendingChatMessage>(
              `${key}/${id}`,
              { method: "DELETE" }
            );
            void mutate<PendingChatMessage[]>(
              key,
              (current = []) => current.filter((message) => message.id !== id),
              { revalidate: false }
            );
            return withdrawn;
          } catch (failure) {
            toastPendingFailure(failure, t("withdrawFailed"));
            void mutate(key);
            return null;
          }
        }),
      interrupt: async (id) => {
        await request(async (key) => {
          if (sessionId) await flushToolOptions(sessionId);
          try {
            await errorHandlingFetchWith<PendingChatMessage>(
              `${key}/${id}/interrupt`,
              { method: "POST" }
            );
          } catch (failure) {
            toastPendingFailure(failure, t("interruptFailed"));
          } finally {
            void mutate(key);
          }
        });
      },
    };
  }, [
    enabled,
    messages,
    error,
    busy,
    needsResponseSelection,
    sessionId,
    pendingKey,
    statusSessionId,
    mutate,
    onMessageSaved,
    t,
    showPendingRequest,
  ]);
}

interface UseSendChatMessageFromURLProps {
  /** From `useChatController`, which needs more than this hook can see. */
  onSubmit: (props: OnSubmitProps) => void;
  /** Where the filters a URL names are written: the chat's own configuration. */
  toolConfiguration: ToolConfigurationHandle;
}

/**
 * Sends the message a URL asks for, scoped by the filters that URL names.
 *
 * A link into the app can carry both a prompt and a search scope —
 * `?sources=slack&user-prompt=…&send-on-load=true` — which is how the Chrome
 * extension, an agent preview, and a shared link all open a chat that is
 * already narrowed and already asking.
 *
 * Two arrivals are handled: the page loading with `send-on-load` set, and a
 * `PAGE_CHANGE` message posted by the extension while the page stays put.
 * Both queue the query rather than sending in place, because sending is
 * gated twice:
 *
 * 1. A query naming sources, sets or tags waits for that data to settle —
 *    resolving names against a list still in flight would scope the send
 *    wrong and persist that wrong scope on the chat. A fetch that errors
 *    counts as settled: its names match nothing, so that dimension falls
 *    back to unfiltered — the pre-refactor behavior — rather than the
 *    send waiting forever.
 * 2. The submit happens one render after the filters are written, so it
 *    reads the configuration it just scoped instead of the previous one.
 *
 * `send-on-load` is stripped from the URL afterwards, so a refresh does not
 * send the message a second time.
 *
 * Everything reachable from context is read here — the filters, the project's
 * files, and the sources, sets and tags a name resolves against. Only the
 * submit itself comes from the caller, because it is not context.
 */
export function useSendChatMessageFromURL({
  onSubmit,
  toolConfiguration,
}: UseSendChatMessageFromURLProps) {
  const navigation = useNavigation();
  const searchParams = useSearchParams();

  const {
    availableSources,
    isLoading: sourcesLoading,
    settled: sourcesSettled,
  } = useAvailableSources();

  const configuredSources = useMemo(
    () => getConfiguredSources(availableSources),
    [availableSources]
  );

  const [queuedQuery, setQueuedQueryState] = useState<string | null>(null);
  // The page that queued the query. The page being left stays mounted (and
  // hidden) while the next one renders, so a query that settles after the
  // user moved on must not write to the new page's URL or send.
  const queuedPathnameRef = useRef<string | null>(null);
  const setQueuedQuery = useCallback((query: string | null) => {
    queuedPathnameRef.current =
      query === null ? null : window.location.pathname;
    setQueuedQueryState(query);
  }, []);

  // What the queued query asks for. Names that match nothing available are
  // dropped later, so a stale or hand-typed link narrows the search rather
  // than failing it. URLSearchParams already percent-decoded the value;
  // decoding again would corrupt names and throw on a legitimate literal
  // like "100%".
  const queuedRequest = useMemo(() => {
    const params = new URLSearchParams(queuedQuery ?? "");
    const namesIn = (param: string): string[] =>
      params.get(param)?.split(",") ?? [];
    const from = new Date(params.get("from") ?? "");
    const to = new Date(params.get("to") ?? "");
    return {
      message: params.get(SEARCH_PARAM_NAMES.USER_PROMPT),
      sources: namesIn("sources"),
      documentSets: namesIn("documentSets"),
      tags: namesIn("tags"),
      skills: namesIn(SEARCH_PARAM_NAMES.SKILLS),
      // A search sends only the start of a range.
      rangeFrom:
        !isNaN(from.getTime()) && !isNaN(to.getTime())
          ? from.toISOString()
          : null,
    };
  }, [queuedQuery]);

  // Sets and tags are fetched only for a queued query that names them.
  const { documentSets, isLoading: documentSetsLoading } = useDocumentSets(
    queuedRequest.documentSets.length > 0
  );
  const { tags, isLoading: tagsLoading } = useTags(
    queuedRequest.tags.length > 0
  );

  const [pendingMessage, setPendingMessage] = useState<ComposedMessage | null>(
    null
  );

  // Arriving with the parameters already on the URL.
  //
  // Guarded because `navigation.go` only drops `send-on-load` a tick after
  // the query is processed — without this the effect re-runs inside that
  // window and queues the same prompt twice.
  const sentForRef = useRef<string | null>(null);
  useEffect(() => {
    if (!searchParams?.get(SEARCH_PARAM_NAMES.SEND_ON_LOAD)) {
      // The kept chat page outlives the send, so the same hand-off can come again.
      sentForRef.current = null;
      return;
    }
    const query = searchParams.toString();
    if (sentForRef.current === query) return;
    sentForRef.current = query;
    setQueuedQuery(query);
  }, [searchParams, setQueuedQuery]);

  // The extension navigating the embedded page without a reload.
  useEffect(() => {
    function onPageChange(event: MessageEvent) {
      // Only the extension that embeds the page may send prompts: a frame
      // inside it, such as an HTML file preview, must not
      if (window.parent === window || event.source !== window.parent) return;
      if (!/^(chrome|moz)-extension:\/\//.test(event.origin)) return;
      if (event.data?.type !== SUBMIT_MESSAGE_TYPES.PAGE_CHANGE) return;
      try {
        setQueuedQuery(new URL(event.data.href).searchParams.toString());
      } catch (error) {
        console.error("Error parsing URL:", error);
      }
    }

    window.addEventListener("message", onPageChange);
    return () => window.removeEventListener("message", onPageChange);
  }, [setQueuedQuery]);

  // Processes the queued query once every dimension it names has settled.
  // Re-runs as the loading flags flip, so a query that arrived early waits
  // here instead of resolving names against half-fetched lists.
  useEffect(() => {
    if (queuedQuery === null) return;
    if (window.location.pathname !== queuedPathnameRef.current) {
      // Not handled, so the same URL can queue it again on a return.
      sentForRef.current = null;
      setQueuedQuery(null);
      return;
    }
    // Writes are dropped until the composer's configuration binds to its
    // chat, so processing earlier would scope nothing and persist nothing.
    if (!toolConfiguration.ready) return;

    if (
      (queuedRequest.sources.length > 0 && sourcesLoading) ||
      (queuedRequest.documentSets.length > 0 && documentSetsLoading) ||
      (queuedRequest.tags.length > 0 && tagsLoading)
    ) {
      return;
    }
    setQueuedQuery(null);

    // Only the dimensions the URL names are written; the rest keep what the
    // chat already holds — an agent-viewer hand-off arrives with picks this
    // must not clear. A failed source fetch also leaves sources untouched:
    // writing a selection derived from a partial list would persist a wrong
    // scope, where one wide send does not.
    toolConfiguration.setFilters((current) => ({
      selectedSources:
        queuedRequest.sources.length > 0 && sourcesSettled
          ? normalizeSourceSelection(
              configuredSources
                .filter((source) =>
                  queuedRequest.sources.includes(source.internalName)
                )
                .map((source) => source.uniqueKey),
              configuredSources.map((source) => source.uniqueKey)
            )
          : current.selectedSources,
      documentSets:
        queuedRequest.documentSets.length > 0
          ? documentSets
              .map((ds) => ds.name)
              .filter((name) => queuedRequest.documentSets.includes(name))
          : current.documentSets,
      tags:
        queuedRequest.tags.length > 0
          ? tags.filter((tag) => queuedRequest.tags.includes(tag.tag_value))
          : current.tags,
      timeRange:
        queuedRequest.rangeFrom !== null
          ? { from: queuedRequest.rangeFrom }
          : current.timeRange,
    }));

    // Dropped before the replace so a refresh does not resend.
    const params = new URLSearchParams(queuedQuery);
    params.delete(SEARCH_PARAM_NAMES.SEND_ON_LOAD);
    navigation.go(`?${params.toString()}`, { replace: true, scroll: false });

    if (queuedRequest.message)
      setPendingMessage({
        message: queuedRequest.message,
        mentions: queuedRequest.skills.map(
          (name): Mention => ({
            type: "skill",
            name,
          })
        ),
      });
  }, [
    queuedQuery,
    queuedRequest,
    sourcesLoading,
    sourcesSettled,
    documentSetsLoading,
    tagsLoading,
    configuredSources,
    documentSets,
    tags,
    navigation,
    toolConfiguration,
    setQueuedQuery,
  ]);

  // Submits one render after the filter write above landed, so `onSubmit`'s
  // closure reads the configuration the query scoped, not the previous one.
  useEffect(() => {
    if (pendingMessage === null) return;
    setPendingMessage(null);
    onSubmit({
      ...pendingMessage,
      currentMessageFiles: [],
    });
  }, [pendingMessage, onSubmit]);
}

/** Only the latest root's explicit wait holds its footer. A named wait
 * can finish while other agents on the same branch keep working. */
export function useAgentWaitProgress(
  sessionId: string | null,
  response: Message | undefined,
  status: ChatSessionStatus | undefined
) {
  const packets = response?.packets;
  const wait = useMemo(
    () =>
      sessionId &&
      packets &&
      response?.type === "assistant" &&
      (!response.responseStatus || response.responseStatus === "complete")
        ? terminalAgentWait(packets)
        : null,
    [
      sessionId,
      packets,
      response?.packetCount,
      response?.type,
      response?.responseStatus,
    ]
  );
  const { agents, loaded } = useChatSubagents(wait ? sessionId : null);
  if (!wait) return null;
  const waiting = agents.some(
    (agent) =>
      isLiveSubagent(agent) &&
      (wait.targets.size > 0
        ? wait.targets.has(agent.id) || wait.targets.has(agent.path)
        : /^\/root\/[^/]+$/.test(agent.path))
  );
  // The agent list can settle one poll before the root starts its follow-up.
  const settling =
    status?.has_active_subagents && (!loaded || !agents.some(isLiveSubagent));
  return waiting || settling ? wait.start : null;
}

export interface PublishedFilesSource {
  sessionId: string;
  loadedPublishedFiles: LoadedPublishedFiles;
  messageTree: MessageTreeState;
}

const NO_PUBLISHED_FILES: PublishedFile[] = [];
const publishedFilesByTree = new WeakMap<
  MessageTreeState,
  { loaded: LoadedPublishedFiles; files: PublishedFile[] }
>();

/**
 * The files the model published in a chat (`chatPublishedFiles`), built once
 * per message tree and loads.
 */
export function publishedFilesOf(
  source: PublishedFilesSource | undefined | null
): PublishedFile[] {
  if (!source) return NO_PUBLISHED_FILES;
  const { sessionId, loadedPublishedFiles: loaded, messageTree } = source;
  const cached = publishedFilesByTree.get(messageTree);
  if (cached && cached.loaded === loaded) return cached.files;
  const files = chatPublishedFiles(loaded, messageTree, sessionId);
  publishedFilesByTree.set(messageTree, { loaded, files });
  return files;
}

const NO_SUBAGENTS: ChatSubagent[] = [];

/** The most agents the agents endpoint returns: the backend's
 * `MAX_DISCOVERED_AGENTS` (onyx/chat/models.py). */
export const MAX_LISTED_SUBAGENTS = 128;

/**
 * The chat's background agents, by the newest response that started them,
 * and `stopAgent`, which stops one agent and the agents below it. They load
 * once the chat's status does, again when it changes whether agents are
 * active or which response is newest, and poll while agents are active. The
 * status polls by `useChatSessionStatus`, also for chats without a queue.
 * `loaded` turns true
 * once a list has been read from the server since the hook mounted.
 */
export function useChatSubagents(sessionId: string | null): ChatSubagents {
  const t = useTranslations("chat.activity.agents");
  // A reader of a shared chat has the chat's shared status, not the owner's:
  // it says that the chat runs, and the list says which agents still do.
  const shared = useAppPosition().sharedChat() === sessionId;
  const { data: ownStatus, mutate: reloadStatus } = useChatSessionStatus(
    shared ? null : sessionId
  );
  const { data: sharedStatus } = useSWR<SharedChatStatus, Error>(
    shared && sessionId ? SWR_KEYS.sharedChatStatus(sessionId) : null,
    errorHandlingFetcher,
    { refreshInterval: SERVER_WORK_POLL_MS }
  );
  const status = shared
    ? sharedStatus && {
        has_active_subagents: sharedStatus.is_processing,
        is_processing: sharedStatus.is_processing,
        latest_response_id: sharedStatus.latest_message_id ?? null,
      }
    : ownStatus;
  const active = status?.has_active_subagents ?? false;
  // A turn's foreground agents, such as the agents that a message names,
  // end with the turn: its end reads the list again.
  const processing = status?.is_processing ?? false;
  const url = sessionId ? SWR_KEYS.chatSessionAgents(sessionId, shared) : "";
  const {
    data,
    error,
    isValidating,
    mutate: reloadAgents,
  } = useSWR<ChatSubagent[], Error>(
    status && sessionId
      ? [url, active, processing, status.latest_response_id]
      : null,
    () => errorHandlingFetcher<ChatSubagent[]>(url),
    {
      // An agent can outlive its turn: the list is read while one of them
      // runs.
      refreshInterval: (latest) =>
        active || (Array.isArray(latest) && latest.some(isLiveSubagent))
          ? SERVER_WORK_POLL_MS
          : 0,
      keepPreviousData: true,
      onErrorRetry: skipRetryOnAuthError,
    }
  );
  // A cached list from an earlier visit is stale until a read here succeeds;
  // SWR keeps the cached list after a failed read.
  const [loaded, setLoaded] = useState(false);
  if (!loaded && data !== undefined && !isValidating && error === undefined) {
    setLoaded(true);
  }
  const stopAgent = useCallback(
    async (agentId: string) => {
      if (!sessionId) return;
      try {
        await errorHandlingFetchWith<unknown>(
          `/api/chat/chat-session/${sessionId}/stop-subagents`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ agent_id: agentId }),
          }
        );
      } catch (failure) {
        toast.error(fetchErrorDetail(failure) ?? t("stopFailed"));
      } finally {
        void reloadStatus();
        void reloadAgents();
      }
    },
    [sessionId, t, reloadStatus, reloadAgents]
  );
  return {
    agents: data ?? NO_SUBAGENTS,
    loaded,
    stopAgent,
  };
}

/**
 * Opens, with `openFile`, the artifact version that the URL names
 * (SEARCH_PARAM_NAMES.ARTIFACT_ID and ARTIFACT_VERSION, which the artifact
 * link page sets) once its chat is `loadedChatId`, the chat that the page
 * shows and has loaded, then drops the parameters so a reload does not open
 * it again. A URL that names a version pins the file's tab to it.
 */
export function useOpenArtifactFromUrl(
  loadedChatId: string | null,
  openFile: (file: PublishedFile, pinVersion: boolean) => void
): void {
  const t = useTranslations("chat.messages");
  const searchParams = useSearchParams();
  const navigation = useNavigation();
  const artifactId = searchParams?.get(SEARCH_PARAM_NAMES.ARTIFACT_ID);
  const version = searchParams?.get(SEARCH_PARAM_NAMES.ARTIFACT_VERSION);
  // Read as the link that sets them, so only a UUID and a whole version
  // number reach the request URL.
  const link = artifactId
    ? parseArtifactLink(
        `/app/artifacts/${artifactId}${version ? `/v${version}` : ""}`
      )
    : null;
  const {
    data: file,
    error,
    isValidating,
  } = useSWR<ChatArtifactFile, Error>(
    link ? SWR_KEYS.chatArtifact(link.artifactId, link.version) : null,
    errorHandlingFetcher
  );
  const pinVersion = link?.version != null;
  // A hidden page keeps its old query, which `go` would put on the shown page.
  const shown = useKeptPageShown();
  useEffect(() => {
    if (!shown || !artifactId || isValidating || !searchParams) return;
    // A cached response of an earlier visit can name an older version, or a
    // file that is gone, which SWR keeps when its reload fails
    if (error) {
      toast.error(t("memoizedLink.artifactError.message"));
    } else if (!file || file.chat_id !== loadedChatId) {
      return;
    } else {
      openFile(file, pinVersion);
    }
    const params = new URLSearchParams(searchParams.toString());
    params.delete(SEARCH_PARAM_NAMES.ARTIFACT_ID);
    params.delete(SEARCH_PARAM_NAMES.ARTIFACT_VERSION);
    navigation.go(`?${params.toString()}`, { replace: true, scroll: false });
  }, [
    shown,
    file,
    error,
    isValidating,
    pinVersion,
    loadedChatId,
    openFile,
    searchParams,
    navigation,
    artifactId,
    t,
  ]);
}

/**
 * The files the model published in a chat: the open chat in the store, or a
 * chat that the page holds, such as a shared chat. The array stays the same
 * while its content does, so a packet that publishes nothing re-renders
 * nothing.
 */
export function usePublishedFiles(
  chat: "current" | PublishedFilesSource | null
): PublishedFile[] {
  return useChatSessionStore(
    useShallow((state) =>
      publishedFilesOf(
        chat === "current"
          ? state.sessions.get(state.currentSessionId ?? "")
          : chat
      )
    )
  );
}

export interface ChatExportMenu {
  /** One row per format, for a menu that lists the formats itself. */
  exportItems: DropdownAction[];
  /** An "Export As…" row that opens the formats in a view of their own. */
  exportMenuItem: DropdownAction;
}

interface ChatExportOption {
  format: ChatExportFormat;
  icon: IconFunctionComponent;
  /** The row's title in a menu that lists the formats itself. */
  title: string;
  /** The row's title in the "Export As…" view. */
  viewTitle: string;
}

/**
 * Menu rows that download a chat's transcript. A failed export shows a toast.
 * Without a session the rows do nothing.
 */
export function useChatExportMenu(
  chatSession: Pick<ChatSession, "id" | "name"> | null,
  // The chat is someone else's, shared: its shared copy is exported.
  shared = false
): ChatExportMenu {
  const t = useTranslations("chat.export");

  async function exportAs(format: ChatExportFormat) {
    if (!chatSession) return;
    try {
      await exportChatSession(
        chatSession.id,
        chatSession.name || UNNAMED_CHAT,
        format,
        shared
      );
    } catch (error) {
      console.error("Failed to export chat:", error);
      toast.error(t("failed.message"));
    }
  }

  const options: ChatExportOption[] = [
    {
      format: "markdown",
      icon: SvgHash,
      title: t("asMarkdown.label"),
      viewTitle: t("markdown.label"),
    },
    {
      format: "text",
      icon: SvgFileText,
      title: t("asPlaintext.label"),
      viewTitle: t("plaintext.label"),
    },
  ];

  return {
    exportItems: options.map(
      ({ format, icon, title }): DropdownAction => ({
        kind: "action",
        id: `export-${format}`,
        icon,
        title,
        onSelect: () => void exportAs(format),
      })
    ),
    exportMenuItem: {
      kind: "action",
      id: "export",
      icon: SvgDownload,
      title: t("menu.label"),
      onSelect: (views) =>
        views.push({
          key: "export",
          items: [
            {
              kind: "action",
              id: "back",
              icon: SvgChevronLeft,
              title: t("menu.label"),
              onSelect: (backViews) => backViews.pop(),
            },
            ...options.map(
              ({ format, icon, viewTitle }): DropdownAction => ({
                kind: "action",
                id: `export-${format}`,
                icon,
                title: viewTitle,
                onSelect: () => void exportAs(format),
              })
            ),
          ],
        }),
    },
  };
}

/** The run status that a chat's sidebar row shows. */
export function useChatRunStatus(sessionId: string): ChatRunStatus | null {
  const local = useToolRequestUi(
    useShallow((state) => ({
      localStatuses: state.localStatuses,
      localAnswers: state.localAnswers,
    }))
  );
  const session = useChatSessionStore((state) => state.sessions.get(sessionId));
  const live = useMemo(
    () => (session ? liveRunStatus(session, local) : null),
    [session, local]
  );
  const unseen = useUnseenRuns((state) => state.unseen.get(sessionId) ?? null);
  return live ?? unseen;
}

/**
 * Records how runs end while their chat is not on screen, and clears that
 * record when the user opens the chat. Mount once, in the app sidebar.
 */
export function useTrackChatRuns(): void {
  const visibleChatId = useAppPosition().chat();
  const visibleChatIdRef = useRef(visibleChatId);

  useEffect(() => {
    visibleChatIdRef.current = visibleChatId;
    if (visibleChatId) useUnseenRuns.getState().markSeen(visibleChatId);
  }, [visibleChatId]);

  useEffect(
    () =>
      useChatSessionStore.subscribe((state, prev) => {
        if (state.sessions === prev.sessions) return;
        for (const [sessionId, session] of state.sessions) {
          const before = prev.sessions.get(sessionId);
          if (
            !before ||
            before === session ||
            session.incognito ||
            session.runMarkerSuppressed ||
            !isWorking(before) ||
            isWorking(session) ||
            sessionId === visibleChatIdRef.current
          )
            continue;
          const ended = endedRunStatus(session);
          if (ended === "failed" || ended === "done")
            useUnseenRuns.getState().markUnseen(sessionId, ended);
        }
      }),
    []
  );
}

/** A background agent's saved conversation, with its live stream. */
interface SubagentHistory {
  messages: BackendMessage[];
  packets: Packet[][];
  stream: { stream_id: number; response_ids: number[] } | null;
}

interface SpawnedSubagents {
  /** The agent for each name; undefined for an empty or unlisted name. */
  agents: (ChatSubagent | undefined)[];
  /**
   * The chat has an agents list. Without one, an undefined agent is unknown,
   * not starting. While the list loads, a spawn still counts as starting, so
   * a running group does not flash done.
   */
  available: boolean;
  /**
   * The list is not cut off at the endpoint's cap, so an agent it lacks has
   * not started yet. In a full list, an older agent can be missing.
   */
  complete: boolean;
}

/**
 * The open chat's agents that the rendering agent spawned with these names,
 * once the agents list holds them.
 */
export function useSpawnedSubagents(
  names: readonly string[]
): SpawnedSubagents {
  const base = useContext(SubagentPathContext);
  const shared = useIsSharedChat();
  const sharedChatId = useAppPosition().sharedChat();
  const ownSessionId = useChatSessionStore((state) => state.currentSessionId);
  const sessionId = shared ? sharedChatId : ownSessionId;
  const { agents } = useChatSubagents(sessionId);
  return {
    agents: names.map((name) =>
      name
        ? agents.find((agent) => agent.path === `${base}/${name}`)
        : undefined
    ),
    available: sessionId !== null,
    complete: agents.length < MAX_LISTED_SUBAGENTS,
  };
}

function isPacket(item: Packet | StreamCursor): item is Packet {
  return "obj" in item;
}

async function* followSubagentStream(
  sessionId: string,
  agentId: string,
  streamId: number,
  cursor: number,
  signal: AbortSignal,
  shared: boolean
): AsyncGenerator<Packet | StreamCursor, void, unknown> {
  const response = await fetch(
    `/api/chat/chat-session/${sessionId}/agents/${agentId}/stream?stream_id=${streamId}&cursor=${cursor}${shared ? "&is_shared=True" : ""}`,
    { signal }
  );
  if (!response.ok)
    throw new FetchError(
      `HTTP error! status: ${response.status}`,
      response.status,
      null
    );
  yield* handleSSEStream<Packet | StreamCursor>(response, signal);
}

const RECONNECT_DELAY_MS = 1000;

interface SubagentTranscript {
  /** The conversation's messages, oldest first. */
  messages: Message[];
  loading: boolean;
  failed: boolean;
}

/**
 * A subagent's conversation: its saved history, and its running response's
 * packets from the live stream, which the saved packets lag. `streamId` is
 * the agents list's live stream for the agent: a new one reloads the history,
 * which names the stream to follow; its end reloads the history too. The
 * history reloads when the stream ends, and a dropped stream resumes from its
 * last cursor. `runId` is the agent's latest run on the selected branch: the
 * history is keyed on it, so another branch's transcript replaces the old one.
 */
export function useSubagentTranscript(
  sessionId: string,
  agentId: string,
  streamId: number | null,
  runId: number | null
): SubagentTranscript {
  const shared = useAppPosition().sharedChat() === sessionId;
  const url = SWR_KEYS.chatSubagentHistory(sessionId, agentId, shared);
  const { data, error, isLoading, mutate } = useSWR<SubagentHistory, Error>(
    [url, runId],
    () => errorHandlingFetcher<SubagentHistory>(url),
    { onErrorRetry: skipRetryOnAuthError, revalidateOnFocus: false }
  );
  const stream = data?.stream ?? null;
  const followed = stream?.stream_id ?? null;
  const liveResponseId = stream?.response_ids[0] ?? null;

  useEffect(() => {
    if (streamId !== followed) void mutate();
  }, [streamId, followed, mutate]);

  const [live, setLive] = useState<{ streamId: number; packets: Packet[] }>({
    streamId: 0,
    packets: [],
  });
  useEffect(() => {
    if (followed === null) return;
    const controller = new AbortController();
    let pending: Packet[] = [];
    let frame: number | null = null;
    const flush = () => {
      frame = null;
      const batch = pending;
      pending = [];
      setLive((current) =>
        current.streamId === followed
          ? { streamId: followed, packets: [...current.packets, ...batch] }
          : { streamId: followed, packets: batch }
      );
    };
    setLive({ streamId: followed, packets: [] });
    void (async () => {
      let cursor = 0;
      let stopped = false;
      // Until the stream sends its stop, or no longer serves this stream
      while (!stopped && !controller.signal.aborted) {
        // The stream sends a cursor after each batch of packets. A batch
        // lands with its cursor, so a drop before it cannot repeat packets
        let batch: Packet[] = [];
        try {
          for await (const item of followSubagentStream(
            sessionId,
            agentId,
            followed,
            cursor,
            controller.signal,
            shared
          )) {
            if (!isPacket(item)) {
              cursor = item.next_cursor;
              if (batch.length > 0) {
                pending.push(...batch);
                if (batch.some((packet) => packet.obj.type === "stop"))
                  stopped = true;
                batch = [];
                if (frame === null) frame = requestAnimationFrame(flush);
              }
              continue;
            }
            const type = item.obj.type;
            if (type === "chat_heartbeat" || type === "replay_end") continue;
            batch.push(item);
          }
        } catch (failure) {
          if (controller.signal.aborted) return;
          if (
            failure instanceof FetchError &&
            [401, 403, 404].includes(failure.status)
          )
            break;
          console.warn("The subagent's live stream dropped", failure);
        }
        if (!stopped)
          await new Promise((resolve) =>
            setTimeout(resolve, RECONNECT_DELAY_MS)
          );
      }
      if (controller.signal.aborted) return;
      if (frame !== null) cancelAnimationFrame(frame);
      flush();
      void mutate();
    })();
    return () => {
      controller.abort();
      if (frame !== null) cancelAnimationFrame(frame);
    };
  }, [sessionId, agentId, followed, mutate]);

  const messages = useMemo(() => {
    if (!data) return [];
    // Each message the parent sends starts a reply that no earlier reply
    // links to as its latest child, so the conversation reads in order
    const chain = [
      ...processRawChatHistory(data.messages, data.packets).values(),
    ].sort((a, b) => (a.messageId ?? 0) - (b.messageId ?? 0));
    const streamed = live.streamId === followed ? live.packets : [];
    if (liveResponseId === null || streamed.length === 0) return chain;
    return chain.map((message) =>
      message.messageId === liveResponseId
        ? { ...message, packets: streamed }
        : message
    );
  }, [data, live, followed, liveResponseId]);

  return {
    messages,
    loading: isLoading,
    failed: error !== undefined,
  };
}

/** A sent user message that Up and Down recall. */
export interface ComposerHistoryEntry extends ComposedMessage {
  /** The message's node in the chat's tree. */
  nodeId: number;
}

interface UseComposerHistoryOptions {
  /** The composer's chat; another chat starts from its newest message. */
  scope: string;
  /** The same chat's scope before the user loads: recall goes on from it. */
  scopeBeforeUser?: string;
  /** The chat's sent user messages, oldest first. */
  history: readonly ComposerHistoryEntry[];
  /** What the composer holds now. */
  composed: ComposedMessage;
  /** Replaces what the composer holds. */
  setMessage: (text: string, mentions?: ComposedMessage["mentions"]) => void;
  /** The composer's editable element. */
  inputRef: React.RefObject<HTMLDivElement | null>;
}

/**
 * Up and Down recall the chat's sent messages in the composer, as a shell
 * recalls its history. Inside a message of several lines they move the caret
 * as usual; on its first line Up copies the message before into the
 * composer, and on its last line Down the message after. The first Up keeps
 * what the user was typing, which the server has not seen, and Down past the
 * newest message puts it back unchanged. An edit to a recalled message makes
 * it the new draft: Up then recalls the newest message again, and Down
 * returns to the edited text. A send starts over from the newest message.
 */
export function useComposerHistory({
  scope,
  scopeBeforeUser,
  history,
  composed,
  setMessage,
  inputRef,
}: UseComposerHistoryOptions) {
  // The shown message's place in `history`; null while the draft shows.
  const [index, setIndex] = useState<number | null>(null);
  const [draft, setDraft] = useState<ComposedMessage | null>(null);
  const newest = history.at(-1)?.nodeId ?? null;
  const [seen, setSeen] = useState({
    scope,
    newest,
    length: history.length,
  });
  if (seen.scope !== scope && seen.scope === scopeBeforeUser) {
    setSeen({ ...seen, scope });
  } else if (seen.scope !== scope) {
    setSeen({ scope, newest, length: history.length });
    setIndex(null);
    setDraft(null);
  } else if (seen.newest !== newest) {
    // A send clears the composer, which ends recall first. Another version
    // of the chat keeps the recalled message on show, so Down still puts
    // the held draft back.
    setSeen({ scope, newest, length: history.length });
    if (index !== null) {
      if (history.length === 0) {
        setIndex(null);
        setDraft(null);
      } else {
        setIndex(Math.min(index, history.length - 1));
      }
    }
  } else if (seen.length !== history.length) {
    // Older messages loaded before the first: the shown message moves.
    setSeen({ scope, newest, length: history.length });
    if (index !== null) {
      const moved = index + history.length - seen.length;
      setIndex(moved >= 0 ? moved : null);
      if (moved < 0) setDraft(null);
    }
  }
  // Set while this hook replaces the composer's text, which is no edit.
  const replacingRef = useRef(false);
  function show(message: ComposedMessage) {
    replacingRef.current = true;
    try {
      setMessage(message.message, message.mentions);
    } finally {
      replacingRef.current = false;
    }
  }

  function showPrevious(element: HTMLElement): boolean {
    const next = index === null ? history.length - 1 : index - 1;
    if (next < 0) return false;
    if (index === null) setDraft(composed);
    const shown = history[next]!;
    setIndex(next);
    show(shown);
    requestAnimationFrame(() => setCursorToEnd(element));
    return true;
  }

  function showNext(element: HTMLElement): boolean {
    if (index === null) return false;
    const next = index + 1;
    if (next >= history.length) {
      const restored = draft ?? { message: "", mentions: [] };
      setDraft(null);
      setIndex(null);
      show(restored);
      requestAnimationFrame(() => setCursorToEnd(element));
      return true;
    }
    const shown = history[next]!;
    setIndex(next);
    show(shown);
    requestAnimationFrame(() => setCursorToStart(element));
    return true;
  }

  return {
    /** What the user was typing before the first Up, while a recalled
     *  message shows; null while the draft shows. */
    heldDraft: index === null ? null : draft,
    /** The composer's text changed other than by Up or Down: what it holds
     *  is the draft now, and the next Up starts from the newest message
     *  again. */
    markEdited(): void {
      if (replacingRef.current) return;
      setIndex(null);
      setDraft(null);
    },
    /** Handles Up or Down in the composer; returns whether it took the key. */
    handleKeyDown(event: React.KeyboardEvent<HTMLDivElement>): boolean {
      if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return false;
      if (
        event.shiftKey ||
        event.altKey ||
        event.ctrlKey ||
        event.metaKey ||
        event.nativeEvent.isComposing
      ) {
        return false;
      }
      const element = inputRef.current;
      if (!element || history.length === 0) return false;
      const edge = event.key === "ArrowUp" ? "top" : "bottom";
      if (!caretOnEdgeLine(element, edge)) return false;
      const moved =
        event.key === "ArrowUp" ? showPrevious(element) : showNext(element);
      if (moved) event.preventDefault();
      return moved;
    },
    /** Up or Down pressed outside the composer: the composer has just taken
     *  focus, so it steps through the history as if the caret were there. */
    recall(direction: "previous" | "next"): void {
      const element = inputRef.current;
      if (!element || history.length === 0) return;
      if (direction === "previous") showPrevious(element);
      else showNext(element);
    },
  };
}

interface SharedChatView {
  source: BackendChatSession | null;
  page: BackendChatSession | null;
  liveTree: Map<number, Message> | null;
}

/**
 * A shared chat's latest page and the message tree to show. While the
 * owner's answer streams, the tree follows the live stream
 * (`followSharedChat`); when it ends, the tree is the saved page's.
 */
export function useSharedChatSession(initial: BackendChatSession | null): {
  page: BackendChatSession | null;
  messageTree: Map<number, Message> | null;
  /** The owner's answer is running and the view follows it live. */
  isStreaming: boolean;
} {
  const [view, setView] = useState<SharedChatView>({
    source: initial,
    page: initial,
    liveTree: null,
  });
  const current: SharedChatView =
    view.source === initial
      ? view
      : { source: initial, page: initial, liveTree: null };
  useEffect(() => {
    // A page can name a stream that started after its `is_processing` read
    if (!initial?.is_processing && !initial?.current_stream) return;
    const controller = new AbortController();
    void followSharedChat(initial, controller.signal, (page, liveTree) =>
      setView({ source: initial, page, liveTree })
    );
    return () => controller.abort();
  }, [initial]);
  const page = current.page;
  // A running answer shows its stream, not its saved placeholder.
  const savedTree = useMemo(
    () =>
      page &&
      prepareSavedChat(
        processRawChatHistory(page.messages, page.packets),
        undefined,
        page.current_stream
      ).messageTree,
    [page]
  );
  return {
    page,
    messageTree: current.liveTree ?? savedTree,
    isStreaming: current.liveTree !== null,
  };
}

interface UseMentionMenuOptions {
  /** The mention tiles in the input (`useContentEditable().mentions`). */
  mentions: readonly Mention[];
  /** Replaces the `/<query>` word with a tile
   * (`useContentEditable().insertMentionTile`). */
  insertMentionTile: (mention: Mention, token: CaretText) => boolean;
  /** The integrations the menu offers after the skills; it offers only the
   * connected ones. */
  integrations: readonly MemberIntegration[];
  /** Offer built-in skills. */
  builtIns: boolean;
}

export interface MentionMenu {
  picker: UseEntryPickerResult;
  /** Puts the entry's tile in the input; the chat's `@` menu shares it. */
  onPick: (entry: PickerEntry, token: CaretText) => void;
  /** Everything the menu can offer, before the typed query filters it. */
  entries: PickerSections;
  /** The input's focus handler: fetches the skills again when they are
   * old. */
  onInputFocus: () => void;
  /** The skills arrived. Before, `entries` has none. */
  skillsLoaded: boolean;
}

/** The `/` menu of a prompt input: the chat skills, then the connected
 * `integrations`. A pick puts a mention tile in the input. At the limit of
 * distinct mentions, the menu offers only what is already picked; a menu
 * with no match stays closed. */
export function useMentionMenu({
  mentions,
  insertMentionTile,
  integrations,
  builtIns,
}: UseMentionMenuOptions): MentionMenu {
  const chatSkills = useChatSkills({ builtIns });
  const all = useMemo(
    (): PickerSections => ({
      skills: chatSkills.entries.skills,
      integrations: integrations
        .filter((integration) => integration.status.state === "connected")
        .map((integration) => ({ kind: "integration" as const, integration })),
    }),
    [chatSkills.entries, integrations]
  );
  const entries = useMemo((): PickerSections => {
    const picked = new Set(mentions.map(mentionKey));
    if (picked.size < MAX_MENTIONS_PER_MESSAGE) return all;
    return {
      skills: all.skills.filter((skill) => picked.has(`skill:${skill.name}`)),
      integrations: all.integrations.filter(({ integration }) =>
        picked.has(`integration:${integration.id}`)
      ),
    };
  }, [all, mentions]);
  const onPick = useCallback(
    (entry: PickerEntry, token: CaretText) => {
      if (entry.kind === "placeholder") return;
      insertMentionTile(
        entry.kind === "agent"
          ? {
              type: "agent",
              persona_id: entry.agent.id,
              name: entry.agent.name,
            }
          : entry.kind === "skill"
            ? { type: "skill", name: entry.name }
            : {
                type: "integration",
                integration_id: entry.integration.id,
                name: entry.integration.name,
              },
        token
      );
    },
    [insertMentionTile]
  );
  const picker = useEntryPicker({
    trigger: MENTION_TRIGGER,
    entries,
    filter: filterMentionEntries,
    onSelect: onPick,
  });
  return {
    picker,
    onPick,
    entries: all,
    onInputFocus: chatSkills.onInputFocus,
    skillsLoaded: chatSkills.loaded,
  };
}

/** The `{{` menu of a prompt input: the placeholders that the prompt fills
 * in. A pick replaces the typed `{{query` with the whole token, as text. */
export function usePlaceholderMenu(
  placeholders: PickerPlaceholder[],
  replaceToken: (token: CaretText, text: string) => boolean
): UseEntryPickerResult {
  return useEntryPicker({
    trigger: PLACEHOLDER_TRIGGER,
    entries: useMemo(
      () => ({ skills: [], integrations: [], placeholders }),
      [placeholders]
    ),
    filter: filterPlaceholderEntries,
    onSelect: useCallback(
      (entry: PickerEntry, token: CaretText) => {
        if (entry.kind === "placeholder") replaceToken(token, entry.token);
      },
      [replaceToken]
    ),
  });
}

/** The placeholders whose token holds the query, ignoring case. A query that
 * reaches a `}` is a token the user finished, so the menu closes. */
function filterPlaceholderEntries(
  { placeholders = [] }: PickerSections,
  query: string
): PickerSections {
  return {
    skills: [],
    integrations: [],
    placeholders: placeholders.filter(
      ({ token }) =>
        !query.includes("}") &&
        token.toLowerCase().includes(query.toLowerCase())
    ),
  };
}

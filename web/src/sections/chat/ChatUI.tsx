"use client";

import React, {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import {
  RATE_LIMITED_ERROR_CODE,
  type ChatState,
  type Message,
} from "@/app/app/types";
import type { MessageTreeState } from "@/app/app/services/messageTree";
import type { ComposedMessage, MessageEdit } from "@/lib/chat/types";
import { OnyxDocument, MinimalOnyxDocument } from "@/lib/search/types";
import HumanMessage from "@/lib/timeline/chat/message/HumanMessage";
import {
  ErrorBanner,
  type ErrorCardProps,
} from "@/lib/timeline/chat/message/ErrorBanner";
import type { MinimalAgent } from "@/lib/agents/types";
import AnswerAgentLabel, {
  withLoadableImage,
} from "@/sections/chat/AnswerAgentLabel";
import {
  chatNeedsAgentLabels,
  namesOtherAgents,
} from "@/lib/timeline/chat/renderers/agent/mentionAnswers";
import { LlmManager } from "@/lib/hooks";
import AgentMessage from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import MultiModelResponseView from "@/lib/timeline/chat/message/MultiModelResponseView";
import { MultiModelResponse } from "@/lib/timeline/chat/message/types";
import {
  getMultiModelChildren,
  getMultiModelResponses,
} from "@/lib/timeline/chat/message/multiModel";
import { SelectedModel } from "@/sections/model-selector/MultiModelSelector";
import { buildModelProviderLookup } from "@/lib/languageModels/options";
import type { LLMProviderDescriptor } from "@/lib/languageModels/types";
import {
  useChatSessionStore,
  type SessionError,
  useCurrentChatState,
  useCurrentMessageHistory,
  useCurrentMessageTree,
  useHasOlderMessages,
  useLoadingError,
  useUncaughtError,
} from "@/app/app/stores/useChatSessionStore";
import {
  useAgentWaitProgress,
  useChatSessionStatus,
  useWaitingToolRequests,
} from "@/lib/chat/hooks";
import WindowedRow, {
  ESTIMATED_ROW_HEIGHT_PX,
} from "@/lib/chatScroll/components/WindowedRow";
import OlderMessagesLoader from "@/sections/chat/OlderMessagesLoader";
import { useOptionalScrollContainer } from "@/lib/chatScroll/components/ScrollContainerContext";
import { cn } from "@opal/utils";
import { Section } from "@opal/layouts";
import { Presence } from "@opal/components";
import {
  CHAT_COLUMN_WIDTH,
  MESSAGE_GAP,
  MESSAGE_GAP_CLASS,
  MESSAGE_GAP_UNDO_CLASS,
  MESSAGE_TOOLBAR_SLOT,
  groupChatTurns,
} from "@/lib/chat/layout";
import { messageRowId } from "@/lib/chat/rowIds";
import { getChatScrollMemory } from "@/lib/chatScroll/scrollMemory";
import { useIsSharedChat } from "@/lib/chat/hooks";

/**
 * Rows at the end of the chat mount on the first render. Rows above them
 * mount once they near the viewport.
 */
const INITIALLY_MOUNTED_ROWS = 6;

/** Rows at the end of the chat that never unmount: the latest turn. */
const PINNED_ROWS = 2;

/**
 * Rows above a saved position that mount on the first render. Below it, rows
 * mount until their cached heights cover the viewport.
 */
const SAVED_ROW_NEIGHBORS = 4;

// Stable fallbacks to avoid changing prop identities on each render
const EMPTY_DOCS: OnyxDocument[] = [];
const EMPTY_CHILDREN_IDS: number[] = [];

/** The error of a response that failed after some of it showed. */
function failureOf(message: Message): ErrorCardProps | undefined {
  if (message.type !== "error" || message.packets.length === 0) {
    return undefined;
  }
  return {
    error: message.errorMessage ?? "",
    errorCode: message.errorCode ?? undefined,
    details: message.errorDetails ?? undefined,
    stackTrace: message.stackTrace,
  };
}

function setScrollTop(root: HTMLElement, top: number) {
  root.scrollTop = top;
}

/** The chat that ChatUI shows. The open chat's store entry by default. */
export interface ChatViewSource {
  replay?: { nodeId: number; run: number };
  messages: Message[];
  messageTree: MessageTreeState | undefined;
  chatState: ChatState;
  error: SessionError | null;
  loadError: string | null;
  hasOlderMessages: boolean;
}

export function useStoreChatViewSource(): ChatViewSource {
  return {
    messages: useCurrentMessageHistory(),
    messageTree: useCurrentMessageTree(),
    chatState: useCurrentChatState(),
    error: useUncaughtError(),
    loadError: useLoadingError(),
    hasOlderMessages: useHasOlderMessages(),
  };
}

const NO_AGENTS: readonly MinimalAgent[] = [];

/**
 * The one message list of `/app` and of a shared chat. Under
 * `SharedChatContext` the list and its controls are read-only, and a shared
 * chat passes no owner actions.
 */
export interface ChatUIProps {
  /** The chat session's agent: an answer with no known agent shows it. */
  activeAgent: MinimalAgent;
  /** The page's title names the chat's agent, so answers that only that
   * agent wrote need no label. Shared chats and the extension have no such
   * title. */
  agentInTitle?: boolean;
  /** The agents the viewer can load, whose images the labels show. */
  agents?: readonly MinimalAgent[];
  /** The chat to show. Without it, the open chat's store entry. */
  source?: ChatViewSource;
  llmManager?: LlmManager;
  /** In a shared chat: the providers that resolve each answer's model icon. */
  llmProviders?: LLMProviderDescriptor[];
  setPresentingDocument: (doc: MinimalOnyxDocument) => void;
  onMessageSelection?: (nodeId: number) => void;
  stopGenerating?: () => void;

  onSubmit?: (
    args: ComposedMessage & {
      messageIdToResend?: number;
      currentMessageFiles: any[];
      regenerationRequest?: {
        messageId: number;
        parentMessage: Message;
      };
      selectedModels?: SelectedModel[];
    }
  ) => Promise<void>;

  onResubmit?: () => void;

  /** Starts an edit of a sent question in the composer. Stable identity. */
  onEditMessage?: (edit: MessageEdit) => void;

  /** Node ID of the latest user message, the scroll anchor. Its row stays
   *  mounted. */
  anchorNodeId?: number;
}

interface AnswerSwapProps {
  /** The row id of the answer shown. */
  swapKey: string;
  /** Where the answer is among the versions of its answer. */
  index: number;
  children: React.ReactNode;
}

/** Swaps one version of an answer for another: a later version comes in
 * from the end, an earlier one from the start. */
function AnswerSwap({ swapKey, index, children }: AnswerSwapProps) {
  const [shown, setShown] = useState({ swapKey, index, back: false });
  let { back } = shown;
  if (shown.swapKey !== swapKey) {
    back = index < shown.index;
    setShown({ swapKey, index, back });
  }
  return (
    // An answer sets its own height: a streamed one grows with each token.
    <Presence.Swap
      swapKey={swapKey}
      direction={back ? "back" : "forward"}
      smoothResize={false}
    >
      {children}
    </Presence.Swap>
  );
}

const ChatUI = React.memo(function ChatUI({
  activeAgent,
  agentInTitle = false,
  agents = NO_AGENTS,
  source,
  llmManager,
  llmProviders,
  setPresentingDocument,
  onMessageSelection,
  stopGenerating,
  onSubmit,
  onResubmit,
  anchorNodeId,
  onEditMessage,
}: ChatUIProps) {
  const storeSource = useStoreChatViewSource();
  const {
    messages,
    messageTree,
    chatState,
    error,
    loadError,
    hasOlderMessages,
  } = source ?? storeSource;
  const shared = useIsSharedChat();
  const currentSessionId = useChatSessionStore(
    (state) => state.currentSessionId
  );
  const sessionId = shared || source ? null : currentSessionId;
  const { data: sessionStatus } = useChatSessionStatus(sessionId);
  const activeWait = useAgentWaitProgress(
    chatState === "input" ? sessionId : null,
    messages.at(-1),
    sessionStatus
  );
  const waitingToolRequests = useWaitingToolRequests();
  const turnInProgress =
    chatState !== "input" ||
    (!shared &&
      !source &&
      waitingToolRequests.some(
        (request) => request.agentName === null && request.kind !== "offer"
      )) ||
    Boolean(sessionStatus?.has_startable_input || sessionStatus?.is_processing);
  const scrollContainer = useOptionalScrollContainer();
  const scrollContainerRef = scrollContainer?.scrollContainerRef;
  // Kept per chat, so a chat opened again lays out its windowed rows at
  // their real heights and its saved position lands exactly. This component
  // remounts per chat, so the first render's chat is the one shown.
  const [fallbackRowHeights] = useState(() => new Map<string, number>());
  const scrollMemory = scrollContainer?.sessionId
    ? getChatScrollMemory(scrollContainer.sessionId)
    : null;
  const rowHeightCache = scrollMemory?.rowHeights ?? fallbackRowHeights;
  // The rows around a saved position mount on the first render, so a chat
  // opened there paints no blank placeholders.
  const [savedRow] = useState(() =>
    scrollMemory?.position?.kind === "row" ? scrollMemory.position : null
  );

  // A page of older messages goes in above the first row. Keep the view
  // still: scroll by the distance the former first row moved. Native scroll
  // anchoring cannot be relied on: Safari has none, and Chrome skips it at
  // the very top, where a page most often arrives.
  const lastScrollTopRef = useRef(0);
  useEffect(() => {
    const root = scrollContainerRef?.current;
    if (!root) return;
    const onScroll = () => {
      lastScrollTopRef.current = root.scrollTop;
    };
    onScroll();
    root.addEventListener("scroll", onScroll, { passive: true });
    return () => root.removeEventListener("scroll", onScroll);
  }, [scrollContainerRef]);

  // Rows are found by their DOM id, which can be the id first shown
  // (messageRowId), not `message-${nodeId}`.
  const firstRowRef = useRef<{ rowId: string; top: number } | null>(null);
  const firstMessage = messages[0];
  const firstRowId = firstMessage ? messageRowId(firstMessage) : undefined;
  useLayoutEffect(() => {
    const root = scrollContainerRef?.current;
    if (firstRowId === undefined) return;

    // Record the first row even before the scroll root attaches (they can
    // mount in the same commit); only the correction needs the root.
    const previous = firstRowRef.current;
    if (root && previous && previous.rowId !== firstRowId) {
      const previousRow = document.getElementById(previous.rowId);
      if (previousRow) {
        // A no-op where the browser's anchoring already moved it.
        const target =
          lastScrollTopRef.current + previousRow.offsetTop - previous.top;
        if (Math.abs(root.scrollTop - target) > 1) setScrollTop(root, target);
      }
    }

    const firstRow = document.getElementById(firstRowId);
    firstRowRef.current = firstRow
      ? { rowId: firstRowId, top: firstRow.offsetTop }
      : null;
  }, [scrollContainerRef, firstRowId]);

  // Reading-width cap on messages, from the page's chat column width.
  const msgWidth = CHAT_COLUMN_WIDTH;

  const modelProviderLookup = buildModelProviderLookup(
    llmManager?.llmProviders ?? llmProviders
  );

  // Use refs to keep callbacks stable while always using latest values
  const onSubmitRef = useRef(onSubmit);

  useEffect(() => {
    onSubmitRef.current = onSubmit;
  }, [onSubmit]);

  const createRegenerator = useCallback(
    (regenerationRequest: { messageId: number; parentMessage: Message }) => {
      return async function () {
        return await onSubmitRef.current?.({
          message: regenerationRequest.parentMessage.message,
          mentions: regenerationRequest.parentMessage.mentions ?? [],
          currentMessageFiles: [],
          messageIdToResend: regenerationRequest.parentMessage.messageId,
          regenerationRequest,
        });
      };
    },
    []
  );

  const savedRowIndex = savedRow
    ? messages.findIndex((message) => messageRowId(message) === savedRow.rowId)
    : -1;
  // The last row to mount below the saved row: the first one whose bottom
  // reaches the viewport's bottom, by cached heights.
  let savedRowMountEnd = savedRowIndex;
  // Scroll memory is per page, so a saved row only exists in the browser.
  if (savedRow && savedRowIndex >= 0 && typeof window !== "undefined") {
    const viewportHeight = window.innerHeight;
    let covered = savedRow.rowOffset;
    while (savedRowMountEnd < messages.length - 1 && covered < viewportHeight) {
      const message = messages[savedRowMountEnd];
      if (!message) break;
      const previous = messages[savedRowMountEnd - 1];
      const ownRow = !(
        (message.type === "assistant" || message.type === "error") &&
        previous?.type === "user" &&
        messageTree &&
        getMultiModelChildren(previous, messageTree)
      );
      if (ownRow) {
        covered +=
          rowHeightCache.get(messageRowId(message)) ?? ESTIMATED_ROW_HEIGHT_PX;
      }
      savedRowMountEnd += 1;
    }
  }

  // The latest answer shows its actions without hover: the last row, or
  // every response of a multi-model turn after the last question.
  const latestUserIndex = messages.findLastIndex((m) => m.type === "user");
  const agentLabels =
    !agentInTitle || chatNeedsAgentLabels(messages, activeAgent.id);

  const renderRow = (
    message: Message,
    i: number,
    multiModelResponses: MultiModelResponse[] | null
  ) => {
    const messageReactComponentKey = messageRowId(message);
    const replay = source?.replay;
    const replaying = replay?.nodeId === message.nodeId;
    const rowsFromEnd = messages.length - i;
    const pinned =
      rowsFromEnd <= PINNED_ROWS ||
      message.is_generating ||
      message.nodeId === anchorNodeId;
    const initiallyMounted =
      rowsFromEnd <= INITIALLY_MOUNTED_ROWS ||
      (savedRowIndex >= 0 &&
        i >= savedRowIndex - SAVED_ROW_NEIGHBORS &&
        i <= savedRowMountEnd);
    const parentMessage = message.parentNodeId
      ? messageTree?.get(message.parentNodeId)
      : null;
    if (message.type === "user") {
      const nextMessage = messages.length > i + 1 ? messages[i + 1] : null;
      const answeringAgent = withLoadableImage(
        multiModelResponses
          ?.map((response) => messageTree?.get(response.nodeId)?.agent)
          .find((agent) => agent !== undefined) ?? activeAgent,
        agents
      );

      return (
        <WindowedRow
          id={messageReactComponentKey}
          key={messageReactComponentKey}
          className={cn("flex flex-col w-full", MESSAGE_GAP_CLASS)}
          pinned={pinned}
          initiallyMounted={initiallyMounted}
          heightCache={rowHeightCache}
        >
          <div
            className={cn("w-full self-center", msgWidth)}
            data-chat-transcript-column
          >
            <HumanMessage
              disableSwitchingForStreaming={
                (nextMessage && nextMessage.is_generating) || false
              }
              stopGenerating={stopGenerating}
              content={message.message}
              files={message.files}
              setPresentingDocument={setPresentingDocument}
              mentions={message.mentions}
              timeSent={message.timeSent}
              messageId={message.messageId}
              nodeId={message.nodeId}
              onEdit={chatState === "input" ? onEditMessage : undefined}
              otherMessagesCanSwitchTo={
                parentMessage?.childrenNodeIds ?? EMPTY_CHILDREN_IDS
              }
              onMessageSelection={onMessageSelection}
            />
          </div>

          {multiModelResponses && agentLabels && (
            <div className={cn("w-full self-center -mbe-4.5", msgWidth)}>
              <AnswerAgentLabel agent={answeringAgent} />
            </div>
          )}
          {multiModelResponses && (
            <MultiModelResponseView
              replay={replay}
              responses={multiModelResponses}
              chatState={{
                agent: answeringAgent,

                docs: EMPTY_DOCS,
                citations: undefined,
                setPresentingDocument,
                overriddenModel: llmManager?.currentLlm?.modelName,
              }}
              llmManager={llmManager ?? null}
              parentMessage={message}
              otherMessagesCanSwitchTo={
                parentMessage?.childrenNodeIds ?? EMPTY_CHILDREN_IDS
              }
              onMessageSelection={onMessageSelection}
              selectionDisabled={chatState !== "input"}
              hideFooter={i === latestUserIndex && turnInProgress}
              alwaysShowFooter={i === latestUserIndex}
            />
          )}
        </WindowedRow>
      );
    } else if (message.type === "agent_results") {
      // The follow-up continues the turn, as T3 Code shows it: the hidden
      // question takes no room, but keeps its row for the scroll anchor.
      // The margin takes back the turn's gap after this empty row, so the
      // follow-up sits one gap below the answer, not two.
      return (
        <WindowedRow
          id={messageReactComponentKey}
          key={messageReactComponentKey}
          className={cn("w-full self-center", MESSAGE_GAP_UNDO_CLASS, msgWidth)}
          pinned={pinned}
          initiallyMounted={initiallyMounted}
          heightCache={rowHeightCache}
        >
          <div data-agent-results aria-hidden />
        </WindowedRow>
      );
    } else if (message.type === "assistant" || message.type === "error") {
      const previousMessage = i !== 0 ? messages[i - 1] : null;
      const continued = messages[i + 1]?.type === "agent_results";
      const isLatest = i === messages.length - 1;
      const pendingFooter = isLatest && (turnInProgress || activeWait !== null);

      if (previousMessage?.type === "user" && multiModelResponses) {
        return null;
      }

      // A shared chat has no selected model: the footer shows the answer's
      // own model, read-only.
      const ownModel = shared ? message.modelDisplayName : undefined;
      // A live answer has no saved agent yet: the chat's agent writes it.
      const answeringAgent = withLoadableImage(
        message.agent ?? activeAgent,
        agents
      );
      const chatStateData = {
        isReplay: replaying,
        agent: answeringAgent,
        docs: message.documents ?? EMPTY_DOCS,
        citations: message.citations,
        setPresentingDocument,
        overriddenModel: shared
          ? (ownModel ?? undefined)
          : llmManager?.currentLlm?.modelName,
        overriddenModelProvider: ownModel
          ? modelProviderLookup.get(ownModel)
          : undefined,
        researchType: message.researchType,
      };

      const siblings = parentMessage?.childrenNodeIds ?? EMPTY_CHILDREN_IDS;
      // An answer with other versions keeps one row for all of them, so a
      // switch swaps the answer inside the row and does not remount the row.
      const switchable = !!parentMessage && siblings.length > 1;
      // Retry runs on the last message, after the user's own message.
      const canResubmitError =
        chatState === "input" &&
        previousMessage?.type === "user" &&
        i === messages.length - 1;
      const canRetryError =
        canResubmitError &&
        (message.isRetryable ?? true) &&
        message.errorCode !== RATE_LIMITED_ERROR_CODE;
      const answer = (
        // Keyed by the answer: a swap without animation (reduced motion)
        // keeps the instance, and one answer's local state must not show
        // in the next.
        <React.Fragment key={replaying ? replay.run : messageReactComponentKey}>
          {/* An answer that opens with named agents' answers labels each
              part itself. */}
          {agentLabels &&
            !namesOtherAgents(parentMessage?.mentions, answeringAgent.id) && (
              <AnswerAgentLabel agent={answeringAgent} />
            )}
          {(message.type !== "error" || message.packets.length > 0) && (
            <AgentMessage
              activeWait={isLatest ? (activeWait ?? undefined) : undefined}
              rawPackets={message.packets}
              packetCount={message.packetCount}
              restoredPacketCount={message.restoredPacketCount}
              chatState={chatStateData}
              nodeId={message.nodeId}
              messageId={message.messageId}
              currentFeedback={message.currentFeedback}
              llmManager={llmManager ?? null}
              otherMessagesCanSwitchTo={
                parentMessage?.childrenNodeIds ?? EMPTY_CHILDREN_IDS
              }
              onMessageSelection={onMessageSelection}
              // A failed response offers Regenerate only when Retry can run.
              onRegenerate={
                onSubmit && (message.type !== "error" || canRetryError)
                  ? createRegenerator
                  : undefined
              }
              parentMessage={previousMessage}
              processingDurationSeconds={message.processingDurationSeconds}
              // A response that its agents' results continue has no toolbar.
              timeSent={
                continued || pendingFooter ? undefined : message.timeSent
              }
              hideFooter={replaying || continued || pendingFooter}
              // A response that failed after some of it showed ends with the
              // error's card, before its toolbar.
              failure={failureOf(message)}
              alwaysShowFooter={isLatest}
              disableTTS={message.type === "error"}
              contextCompacted={message.contextCompacted}
            />
          )}
          {/* The agents' results follow: this response has no toolbar, and
              keeps the room of one. */}
          {continued && <div aria-hidden className={MESSAGE_TOOLBAR_SLOT} />}
          {message.type === "error" && message.packets.length === 0 && (
            <ErrorBanner
              resubmit={canResubmitError ? onResubmit : undefined}
              error={message.errorMessage ?? ""}
              errorCode={message.errorCode ?? undefined}
              isRetryable={message.isRetryable ?? true}
              details={message.errorDetails ?? undefined}
              stackTrace={message.stackTrace}
              timeSent={message.timeSent}
              alwaysShowFooter={i === messages.length - 1}
            />
          )}
        </React.Fragment>
      );

      return (
        <WindowedRow
          id={messageReactComponentKey}
          key={
            switchable
              ? `answers-${messageRowId(parentMessage)}`
              : messageReactComponentKey
          }
          className={cn("w-full self-center", msgWidth)}
          pinned={pinned}
          initiallyMounted={initiallyMounted}
          heightCache={rowHeightCache}
        >
          {switchable ? (
            <AnswerSwap
              swapKey={messageReactComponentKey}
              index={siblings.indexOf(message.nodeId)}
            >
              {answer}
            </AnswerSwap>
          ) : (
            answer
          )}
        </WindowedRow>
      );
    }
    return null;
  };

  // Error banners belong to the latest turn, inside its height, so they
  // sit under its reply and not a viewport below it.
  const errorContent = error ? (
    <ErrorBanner {...error} />
  ) : loadError ? (
    <ErrorBanner
      resubmit={chatState === "input" ? onResubmit : undefined}
      error={loadError}
    />
  ) : null;
  // Inside a turn the banner sets its own space below the reply; with no
  // messages it renders outside any turn.
  const errorBanner = errorContent && (
    <div className={cn("py-4 w-full self-center", msgWidth)}>
      {errorContent}
    </div>
  );

  // Each turn (a user message and its replies) is one group, so a row never
  // changes parent when a turn arrives. The latest turn fills the viewport
  // less the 1rem anchor offset and the list's 2rem bottom padding: at the
  // end of the chat, its user message sits 1rem below the top. Pure layout,
  // so it is the same in every browser and tab.
  const turns = groupChatTurns(messages);

  return (
    <>
      <div
        className={cn(
          "flex flex-col w-full h-full pt-4 pb-8",
          MESSAGE_GAP_CLASS
        )}
      >
        {hasOlderMessages && <OlderMessagesLoader className={msgWidth} />}

        {turns.map((turn, turnIndex) => {
          const multiModelResponses =
            turn.first.type === "user" && messageTree
              ? getMultiModelResponses(
                  turn.first,
                  messageTree,
                  modelProviderLookup
                )
              : null;
          const latest = turnIndex === turns.length - 1;
          return (
            <Section
              key={messageRowId(turn.first)}
              data-chat-turn
              justifyContent="start"
              height="fit"
              gap={MESSAGE_GAP}
              className={cn(
                latest &&
                  "min-h-[calc(100cqh-3rem-var(--app-composer-height,0px))]"
              )}
            >
              {turn.rows.map((message, offset) =>
                renderRow(
                  message,
                  turn.startIndex + offset,
                  multiModelResponses
                )
              )}
              {latest && errorBanner}
            </Section>
          );
        })}

        {turns.length === 0 && errorBanner}
      </div>
    </>
  );
});
ChatUI.displayName = "ChatUI";

export default ChatUI;

import type { BackendChatSession, ChatStream, Message } from "@/app/app/types";
import { processRawChatHistory, resumeStream } from "@/app/app/services/lib";
import {
  getLatestMessageChain,
  getLatestTurn,
  getMessageByMessageId,
} from "@/app/app/services/messageTree";
import { FetchError } from "@/lib/fetcher";
import { retryRequest, spreadDelay } from "@/lib/retry";
import {
  mergeLatestChatPage,
  reloadChatPublishedFiles,
} from "@/lib/chat/pagedSession";
import { type ChatLoad, startChatLoad } from "@/lib/chat/publishedFiles";
import type { ChatHistoryPage } from "@/lib/chat/types";
import type { Packet } from "@/app/app/services/streamingModels";
import {
  useChatSessionStore,
  type SessionError,
} from "@/app/app/stores/useChatSessionStore";
import { packetRecipient } from "@/lib/chat/packetReads";
import { isBrowserOpenStart } from "@/lib/chat/browser/stream";
import { openAgentBrowser } from "@/lib/chat/browser/agentBrowser";
import {
  asksUser,
  NO_LOCAL_DECISIONS,
  readWaitingToolRequests,
} from "@/lib/chat/toolApprovals";
import {
  CHAT_STATUS_POLL_MS,
  fetchSettledChatSession,
  readChatSessionStatus,
  waitForChatResponseEnd,
} from "@/lib/chat/sessionReadiness";

interface SettleChatSessionOptions {
  sessionId: string;
  controller: AbortController;
  errorMessage: string;
  mode?: "completion" | "recovery";
  refreshHistory?: boolean;
  /** Resume returned 404: the stream has no buffer, so it cannot reattach. */
  streamUnavailable?: boolean;
  /** The reader failed before its first batch, so its answers are unread. */
  streamUnread?: boolean;
  /** A send failed before it attached a reader. */
  preparationError?: SessionError;
}

// Tools whose calls can change the chat's published files without file
// packets. An artifact list or read reloads the list too.
const PUBLISHED_FILE_TOOL_NAMES = new Set([
  "library_manage_library",
  "artifact",
]);

/** The rows a stream writes, in model-index order; null when one is missing. */
export function streamResponses(
  tree: Map<number, Message>,
  stream: ChatStream
): Message[] | null {
  const responses: Message[] = [];
  for (const responseId of stream.response_ids) {
    const response = getMessageByMessageId(tree, responseId);
    if (response?.type !== "assistant" && response?.type !== "error")
      return null;
    responses.push(response);
  }
  return responses.length > 0 ? responses : null;
}

export function preserveFailedMessages(
  saved: Map<number, Message>,
  local: Map<number, Message>
): Map<number, Message> {
  const latest = getLatestMessageChain(local).at(-1);
  for (const node of local.values()) {
    if (node.type !== "error") continue;
    const savedNode =
      node.messageId === undefined ? undefined : saved.get(node.messageId);
    if (!savedNode) {
      // Keep the current rejected turn for retry; older rejected attempts are local only.
      if (node.nodeId === latest?.nodeId) return local;
      continue;
    }
    // A reserved row can contain fallback text without a saved execution
    // outcome. A parked answer's saved packets hold its waiting requests.
    const hasSavedAnswer =
      savedNode.type === "assistant" &&
      (savedNode.responseStatus === undefined
        ? Boolean(savedNode.message || savedNode.files.length > 0)
        : savedNode.responseStatus === "complete" ||
          savedNode.responseStatus === "limit" ||
          savedNode.responseStatus === "cancelled" ||
          savedNode.responseStatus === "suspended");
    if (savedNode.type === "error" || hasSavedAnswer) {
      continue;
    }
    saved.set(savedNode.nodeId, {
      ...savedNode,
      type: "error",
      message: node.message,
      errorMessage: node.errorMessage,
      errorCode: node.errorCode,
      stackTrace: node.stackTrace,
      isRetryable: node.isRetryable,
      errorDetails: node.errorDetails,
      packets: node.packets,
      restoredPacketCount: node.restoredPacketCount,
      packetCount: node.packetCount,
      // A finished run waits for nothing, so its local stop is real.
      streamLost: node.streamLost && savedNode.responseStatus === "running",
    });
  }
  return saved;
}

/**
 * Saved history ready to display, with the live stream a reader should replay.
 * Rows that hold a replay cursor of the same stream keep the output this
 * browser already received; other rows replay from the stream's start.
 */
export function prepareSavedChat(
  saved: Map<number, Message>,
  local: Map<number, Message> | undefined,
  stream: ChatStream | null | undefined
): { messageTree: Map<number, Message>; replayStream: ChatStream | null } {
  const responses = stream ? streamResponses(saved, stream) : null;
  if (!stream || !responses) return { messageTree: saved, replayStream: null };
  const localResponses = local ? streamResponses(local, stream) : null;
  const retained = localResponses?.every(
    (response) => response.replay?.streamId === stream.stream_id
  )
    ? localResponses
    : undefined;
  const messageTree = new Map(saved);
  responses.forEach((node, index) => {
    const kept = retained?.[index];
    if (kept)
      messageTree.set(node.nodeId, {
        ...kept,
        nodeId: node.nodeId,
        parentNodeId: node.parentNodeId,
        childrenNodeIds: node.childrenNodeIds,
        latestChildNodeId: node.latestChildNodeId,
      });
    else
      messageTree.set(node.nodeId, {
        ...node,
        // Replay rebuilds a row this client marked failed when its stream dropped.
        ...(node.streamLost && {
          type: "assistant",
          errorMessage: undefined,
          errorCode: undefined,
          stackTrace: undefined,
          isRetryable: undefined,
          errorDetails: undefined,
          streamLost: undefined,
        }),
        message: "",
        packets: [],
        restoredPacketCount: undefined,
        packetCount: 0,
        replay: undefined,
      });
  });
  return { messageTree, replayStream: stream };
}

/**
 * Merge the latest saved page into local history. Local failed turns stay for
 * retry, and the sources panel stays on the selected response.
 */
function mergeSavedHistory(
  saved: BackendChatSession,
  current: ChatHistoryPage & { selectedNodeIdForDocDisplay: number | null }
): ChatHistoryPage & { selectedNodeIdForDocDisplay: number | null } {
  const page = mergeLatestChatPage(saved, current);
  const messageTree = preserveFailedMessages(
    page.messageTree,
    current.messageTree
  );
  const selected = current.selectedNodeIdForDocDisplay;
  if (messageTree === current.messageTree)
    return {
      messageTree,
      hasOlderMessages: current.hasOlderMessages,
      selectedNodeIdForDocDisplay: selected,
    };
  const selectedMessageId =
    selected === null
      ? undefined
      : current.messageTree.get(selected)?.messageId;
  return {
    messageTree,
    hasOlderMessages: page.hasOlderMessages,
    selectedNodeIdForDocDisplay:
      selectedMessageId === undefined
        ? null
        : (messageTree.get(selectedMessageId)?.nodeId ?? null),
  };
}

/**
 * The saved copies of `answers` in `page`, by node ID, linked where the
 * answers sit in the local tree. Incognito reads saved answers only where a
 * chat that saves content must have them, such as an answer that asked for
 * approval or asked questions.
 */
function savedAnswers(
  page: BackendChatSession,
  answers: Message[]
): Map<number, Message> {
  const saved = processRawChatHistory(page.messages, page.packets);
  const copies = new Map<number, Message>();
  for (const answer of answers) {
    const copy =
      answer.messageId == null
        ? undefined
        : getMessageByMessageId(saved, answer.messageId);
    if (copy)
      copies.set(answer.nodeId, {
        ...copy,
        nodeId: answer.nodeId,
        parentNodeId: answer.parentNodeId,
        childrenNodeIds: answer.childrenNodeIds,
        latestChildNodeId: answer.latestChildNodeId,
      });
  }
  return copies;
}

// One refresh per session owner, so its overlapping status checks share it.
// A newer owner, such as a continuation's reader, starts its own.
const refreshingSessions = new Map<
  string,
  {
    refresh: Promise<void>;
    branchSave?: Promise<void>;
    controller: AbortController;
    reader: Promise<SessionError | void> | undefined;
  }
>();

/**
 * Load and follow a turn the server started while this session had no
 * reader. Incognito keeps its content locally: only its answers that hold
 * approval requests or questions take their saved copies, which only a chat
 * that saves content has. `savedLoad` is a latest page that the caller
 * loaded already, with its load (`startChatLoad`).
 */
export function refreshChatSession(
  sessionId: string,
  errorMessage: string,
  savedLoad?: { page: BackendChatSession; chatLoad: ChatLoad }
): Promise<void> {
  const session = useChatSessionStore.getState().sessions.get(sessionId);
  if (!session) return Promise.resolve();
  const controller = session.abortController;
  const reader = session.readerFinished;
  const { branchSave } = session;
  const existing = refreshingSessions.get(sessionId);
  if (
    existing?.controller === controller &&
    existing.reader === reader &&
    existing.branchSave === branchSave
  )
    return existing.refresh;
  const ownsRefresh = () => {
    const current = useChatSessionStore.getState().sessions.get(sessionId);
    return (
      current?.abortController === controller &&
      current.readerFinished === reader &&
      current.branchSave === branchSave
    );
  };
  const refresh = (async () => {
    try {
      if (branchSave && !savedLoad) {
        await branchSave;
        if (!ownsRefresh()) return;
      }
      const chatLoad =
        savedLoad?.chatLoad ?? startChatLoad(session.messageTree);
      const saved =
        savedLoad?.page ??
        (await retryRequest(
          () => fetchSettledChatSession(sessionId),
          ownsRefresh
        ));
      const store = useChatSessionStore.getState();
      const current = store.sessions.get(sessionId);
      if (!current || !ownsRefresh()) return;
      if (current.incognito) {
        const answers = [...current.messageTree.values()].filter(
          (message) => message.type === "assistant" || message.type === "error"
        );
        const copies = savedAnswers(saved, answers);
        // The latest page holds every reply with a waiting card, so a loaded
        // older reply outside it that still shows one was resolved
        // elsewhere: it is read again from the page that ends at it.
        const stale = new Set(
          readWaitingToolRequests(current.messageTree, NO_LOCAL_DECISIONS)
            .map(({ response }) => response)
            .filter((response) => !copies.has(response.nodeId))
        );
        for (const answer of stale) {
          const next =
            answer.latestChildNodeId == null
              ? undefined
              : current.messageTree.get(answer.latestChildNodeId)?.messageId;
          if (next == null) continue;
          const page = await retryRequest(
            () => fetchSettledChatSession(sessionId, { beforeMessageId: next }),
            ownsRefresh
          );
          for (const [nodeId, copy] of savedAnswers(page, [answer]))
            copies.set(nodeId, copy);
        }
        const latest = useChatSessionStore.getState().sessions.get(sessionId);
        if (!latest || !ownsRefresh()) return;
        const messageTree = new Map(latest.messageTree);
        for (const [nodeId, copy] of copies)
          if (asksUser(copy.packets)) messageTree.set(nodeId, copy);
        store.applyLoadedSession(sessionId, saved, chatLoad, {
          messageTree,
        });
        if (saved.current_stream)
          followChatStream(sessionId, saved.current_stream, errorMessage);
        return;
      }
      const merged = mergeSavedHistory(saved, current);
      const stream = saved.current_stream ?? null;
      const { messageTree, replayStream } = prepareSavedChat(
        merged.messageTree,
        current.messageTree,
        stream
      );
      const busy = Boolean(saved.is_processing || saved.current_stream);
      store.applyLoadedSession(sessionId, saved, chatLoad, {
        messageTree,
        hasOlderMessages: merged.hasOlderMessages,
        selectedNodeIdForDocDisplay: merged.selectedNodeIdForDocDisplay,
        chatState: busy ? "streaming" : "input",
        sendAcknowledged: stream ? Promise.resolve(stream) : undefined,
        readerFinished: undefined,
        regenerationState: null,
        streamingStartTime: busy ? Date.now() : undefined,
        uncaughtError:
          current.uncaughtError?.error === errorMessage
            ? null
            : current.uncaughtError,
      });
      if (busy)
        void followChatSession({
          sessionId,
          controller,
          errorMessage,
          stream: replayStream,
          messageMap: messageTree,
        });
    } catch (error) {
      if (!ownsRefresh()) return;
      console.error("Could not refresh the chat session", { sessionId, error });
      useChatSessionStore.getState().updateSessionData(sessionId, {
        chatState: "unconfirmed",
        uncaughtError: { error: errorMessage },
      });
    }
  })().finally(() => {
    if (refreshingSessions.get(sessionId)?.refresh === refresh)
      refreshingSessions.delete(sessionId);
  });
  refreshingSessions.set(sessionId, {
    refresh,
    controller,
    reader,
    branchSave,
  });
  return refresh;
}

/** Release input only after the same request has finished execution and storage. */
export async function settleChatSession({
  sessionId,
  controller,
  errorMessage,
  mode = "completion",
  refreshHistory = true,
  streamUnavailable = false,
  streamUnread = false,
  preparationError,
}: SettleChatSessionOptions): Promise<void> {
  const session = useChatSessionStore.getState().sessions.get(sessionId);
  const sendAcknowledged = session?.sendAcknowledged;
  const readerFinished = session?.readerFinished;
  const ownsSettlement = () => {
    const current = useChatSessionStore.getState().sessions.get(sessionId);
    return (
      current?.abortController === controller &&
      current.readerFinished === readerFinished &&
      current.chatState !== "input"
    );
  };
  if (!ownsSettlement()) return;
  try {
    let stream: ChatStream | null | undefined;
    if (sendAcknowledged) {
      try {
        stream = await sendAcknowledged;
      } catch (error) {
        // Explicit recovery checks server state after the original send failed.
        if (mode !== "recovery") throw error;
      }
      if (!ownsSettlement()) return;
    }
    let sendError: SessionError | void = preparationError;
    if (readerFinished) {
      sendError = await readerFinished;
      if (!ownsSettlement()) return;
    }
    // Keep the rejected send visible without marking the followed run failed.
    const handoffError: SessionError | undefined = sendError
      ? { ...sendError, affectsRunStatus: false }
      : undefined;
    const preserveHandoffError = () => {
      if (handoffError) {
        useChatSessionStore
          .getState()
          .setUncaughtError(sessionId, handoffError);
      }
    };
    // A reader that lost a running stream reattaches: from its saved cursor,
    // or from the start into reset rows. The received rows stay on screen
    // until the replay delivers its first batch.
    const local = useChatSessionStore.getState().sessions.get(sessionId);
    if (
      stream &&
      !streamUnavailable &&
      local &&
      local.chatState !== "cancelling" &&
      streamResponses(local.messageTree, stream)?.some(
        (response) =>
          response.streamLost ||
          !response.packets.some((packet) => packet.obj.type === "stop")
      )
    ) {
      await new Promise<void>((resolve) =>
        setTimeout(resolve, spreadDelay(CHAT_STATUS_POLL_MS))
      );
      const status = await retryRequest(
        () => readChatSessionStatus(sessionId),
        ownsSettlement
      );
      const current = useChatSessionStore.getState().sessions.get(sessionId);
      if (!current || !ownsSettlement()) return;
      if (
        status.is_processing &&
        status.current_stream?.stream_id === stream.stream_id &&
        current.chatState !== "cancelling"
      ) {
        const { messageTree, replayStream } = prepareSavedChat(
          current.messageTree,
          current.messageTree,
          stream
        );
        if (replayStream) {
          useChatSessionStore.getState().updateSessionData(sessionId, {
            chatState: "streaming",
            uncaughtError:
              handoffError ??
              (current.uncaughtError?.error === errorMessage
                ? null
                : current.uncaughtError),
          });
          void followChatSession({
            sessionId,
            controller,
            errorMessage,
            mode,
            stream: replayStream,
            messageMap: messageTree,
          });
          return;
        }
      }
    }
    let next = await waitForChatResponseEnd(sessionId, stream?.stream_id);
    if (!ownsSettlement()) return;
    // Incognito keeps output locally, so it replays no history. It follows a
    // later stream of its own answers, such as an approved answer's
    // continuation, and waits through other turns. A Stop waits through it.
    while (next && session?.incognito) {
      const local = useChatSessionStore.getState().sessions.get(sessionId);
      if (
        local &&
        local.chatState !== "cancelling" &&
        streamResponses(local.messageTree, next)
      ) {
        preserveHandoffError();
        followChatStream(sessionId, next, errorMessage);
        return;
      }
      next = await waitForChatResponseEnd(sessionId, next.stream_id);
      if (!ownsSettlement()) return;
    }
    if (next) {
      preserveHandoffError();
      await refreshChatSession(sessionId, errorMessage);
      return;
    }
    let historyLoaded = false;
    if (refreshHistory || mode === "recovery") {
      const chatLoad = startChatLoad(
        useChatSessionStore.getState().sessions.get(sessionId)?.messageTree
      );
      const settled = session?.incognito
        ? undefined
        : await retryRequest(
            () => fetchSettledChatSession(sessionId),
            ownsSettlement
          );
      if (!ownsSettlement()) return;
      if (settled?.is_processing || settled?.current_stream) {
        preserveHandoffError();
        await refreshChatSession(sessionId, errorMessage, {
          page: settled,
          chatLoad,
        });
        return;
      }
      const store = useChatSessionStore.getState();
      const current = store.sessions.get(sessionId);
      if (!current) return;
      // Incognito history can contain only usage metadata. Live content stays local.
      if (settled && !settled.incognito) {
        const merged = mergeSavedHistory(settled, current);
        const latestType = getLatestMessageChain(merged.messageTree).at(
          -1
        )?.type;
        historyLoaded = true;
        store.applyLoadedSession(sessionId, settled, chatLoad, {
          ...merged,
          uncaughtError:
            current.uncaughtError?.affectsRunStatus !== false &&
            (latestType === "assistant" || latestType === "error")
              ? null
              : current.uncaughtError,
        });
      } else {
        // Content-free history cannot close a lost stream. Confirmed idle can.
        // Only a chat that saves content parks an answer or asks the user,
        // so a parked answer, and an answer that asked, take their
        // saved copies: the answers of a lost stream, or of a named stream
        // that ended before this browser could read it.
        const lost = getLatestTurn(current.messageTree).filter(
          (response) =>
            (response.type === "assistant" || response.type === "error") &&
            (response.streamLost ||
              !response.packets.some((packet) => packet.obj.type === "stop"))
        );
        const unread =
          (streamUnavailable || streamUnread) && stream
            ? (streamResponses(current.messageTree, stream) ?? []).filter(
                (response) => !lost.includes(response)
              )
            : [];
        const candidates = [...lost, ...unread];
        const saved =
          candidates.length > 0
            ? savedAnswers(
                await retryRequest(
                  () => fetchSettledChatSession(sessionId),
                  ownsSettlement
                ),
                candidates
              )
            : new Map<number, Message>();
        if (!ownsSettlement()) return;
        const latest = useChatSessionStore.getState().sessions.get(sessionId);
        if (!latest) return;
        const messageTree = new Map(latest.messageTree);
        let closed = false;
        for (const response of candidates) {
          const copy = saved.get(response.nodeId);
          if (
            copy &&
            (copy.responseStatus === "suspended" || asksUser(copy.packets))
          ) {
            messageTree.set(response.nodeId, copy);
            closed = true;
            continue;
          }
          if (
            !lost.includes(response) ||
            (response.type === "error" && response.packets.length === 0)
          )
            continue;
          const stopped = response.packets.some(
            (packet) => packet.obj.type === "stop"
          );
          const packets: Message["packets"] = stopped
            ? response.packets
            : [
                ...response.packets,
                {
                  placement: { turn_index: 0, tab_index: 0 },
                  obj: { type: "stop" },
                },
              ];
          messageTree.set(response.nodeId, {
            ...response,
            packets,
            packetCount: packets.length,
            streamLost: undefined,
          });
          closed = true;
        }
        if (closed)
          useChatSessionStore
            .getState()
            .updateSessionMessageTree(sessionId, messageTree);
      }
    }
    const store = useChatSessionStore.getState();
    const uncaughtError = store.sessions.get(sessionId)?.uncaughtError ?? null;
    store.updateSessionData(sessionId, {
      uncaughtError:
        sendError ??
        (uncaughtError?.error === errorMessage ? null : uncaughtError),
      chatState: "input",
      regenerationState: null,
      streamingStartTime: undefined,
      sendAcknowledged: undefined,
      readerFinished: undefined,
    });
    const tree = useChatSessionStore
      .getState()
      .sessions.get(sessionId)?.messageTree;
    if (
      !historyLoaded &&
      stream &&
      tree &&
      streamResponses(tree, stream)?.some((response) =>
        response.packets.some(
          (packet) =>
            packet.obj.type === "custom_tool_delta" &&
            PUBLISHED_FILE_TOOL_NAMES.has(packet.obj.tool_name)
        )
      )
    )
      void reloadChatPublishedFiles(sessionId).catch((error: unknown) =>
        console.error("Could not reload the chat's published files", {
          sessionId,
          error,
        })
      );
  } catch (error) {
    if (!ownsSettlement()) return;
    console.error("Could not confirm chat completion", error);
    const store = useChatSessionStore.getState();
    store.updateChatState(sessionId, "unconfirmed");
    store.setUncaughtError(sessionId, { error: errorMessage });
  }
}

const recoveringSessions = new Map<
  string,
  { controller: AbortController; recovery: Promise<void> }
>();

/**
 * Checks an unconfirmed chat again. The user's "Check again" and a status
 * that the server gave again start it, and share one check. Does nothing in
 * any other state.
 */
export function recoverChatSession(
  sessionId: string,
  errorMessage: string
): Promise<void> {
  const session = useChatSessionStore.getState().sessions.get(sessionId);
  if (session?.chatState !== "unconfirmed") return Promise.resolve();
  const controller = session.abortController;
  const existing = recoveringSessions.get(sessionId);
  if (existing?.controller === controller) return existing.recovery;
  const recovery = settleChatSession({
    sessionId,
    controller,
    errorMessage,
    mode: "recovery",
  }).finally(() => {
    if (recoveringSessions.get(sessionId)?.recovery === recovery)
      recoveringSessions.delete(sessionId);
  });
  recoveringSessions.set(sessionId, { controller, recovery });
  return recovery;
}

// Streams this browser reads: a send's own stream or a replay. A stream has
// one reader even if a send, navigation, refresh and decisions overlap.
const streamReaders = new Set<number>();
// The newest stream of each answer, by message ID. A newer stream, such as
// a continuation, takes the answer over; an older reader never writes it
// again, even after the newer reader ends.
const answerWriters = new Map<number, number>();

/** Claims the stream and its answers for one reader; false when another
 * reader has the stream. */
export function claimStreamReader(stream: ChatStream): boolean {
  if (streamReaders.has(stream.stream_id)) return false;
  streamReaders.add(stream.stream_id);
  for (const responseId of stream.response_ids)
    answerWriters.set(responseId, stream.stream_id);
  return true;
}

export function releaseStreamReader(stream: ChatStream): void {
  streamReaders.delete(stream.stream_id);
}

/** Whether the reader of `streamId` still writes the answer `messageId`. */
export function writesAnswer(
  streamId: number | null,
  messageId: number | undefined
): boolean {
  if (streamId === null || messageId === undefined) return true;
  return (answerWriters.get(messageId) ?? streamId) === streamId;
}

/**
 * Follows a stream that the server named, such as the continuation of a
 * response after the user's decisions or answers, from its start into its
 * rows. A stream that this browser already reads keeps its reader, and a
 * stream without rows here is not followed.
 */
export function followChatStream(
  sessionId: string,
  stream: ChatStream,
  errorMessage: string
): void {
  const store = useChatSessionStore.getState();
  const session = store.sessions.get(sessionId);
  if (
    !session ||
    session.chatState === "cancelling" ||
    streamReaders.has(stream.stream_id) ||
    !streamResponses(session.messageTree, stream)
  )
    return;
  const { messageTree, replayStream } = prepareSavedChat(
    session.messageTree,
    session.messageTree,
    stream
  );
  store.updateSessionData(sessionId, {
    chatState: "streaming",
    sendAcknowledged: Promise.resolve(stream),
    readerFinished: Promise.resolve(),
    streamingStartTime: Date.now(),
  });
  void followChatSession({
    sessionId,
    controller: session.abortController,
    errorMessage,
    stream: replayStream,
    messageMap: messageTree,
  });
}

interface FollowChatSessionOptions {
  sessionId: string;
  controller: AbortController;
  errorMessage: string;
  mode?: "completion" | "recovery";
  /** The live stream to replay. Null waits for the server without output. */
  stream: ChatStream | null;
  messageMap: Map<number, Message>;
}

/** Attach to a turn that runs without this browser's original send request. */
export async function followChatSession({
  sessionId,
  stream,
  messageMap,
  controller,
  errorMessage,
  mode = "completion",
}: FollowChatSessionOptions): Promise<void> {
  if (stream === null) {
    await settleChatSession({ sessionId, controller, errorMessage, mode });
    return;
  }
  const streamId = stream.stream_id;
  const responses = streamResponses(messageMap, stream)?.map((response) => ({
    ...response,
  }));
  if (!responses || !claimStreamReader(stream)) {
    return;
  }
  let resolveReaderFinished: () => void = () => {};
  const readerFinished = new Promise<void>((resolve) => {
    resolveReaderFinished = resolve;
  });
  useChatSessionStore.getState().updateSessionData(sessionId, {
    readerFinished,
    sendAcknowledged: Promise.resolve(stream),
  });
  let pendingRestore: Message[] | undefined;
  let published = false;
  // Keep replay attached across navigation without changing the selected chat.
  const ownsStream = () => {
    const session = useChatSessionStore.getState().sessions.get(sessionId);
    return (
      session !== undefined &&
      session.abortController === controller &&
      session.chatState !== "input"
    );
  };
  // Writes only the answers that this stream still writes into the current
  // tree, so a newer stream's rows and other changes stay.
  const publishResponses = (nodes: Message[]) => {
    const store = useChatSessionStore.getState();
    const tree = store.sessions.get(sessionId)?.messageTree;
    if (!tree || !ownsStream()) return;
    const updated = new Map(tree);
    for (const node of nodes)
      if (writesAnswer(streamId, node.messageId))
        updated.set(node.nodeId, node);
    store.updateSessionMessageTree(sessionId, updated);
  };
  const shownRows = () => {
    const tree = useChatSessionStore
      .getState()
      .sessions.get(sessionId)?.messageTree;
    return responses.flatMap(({ nodeId }) => tree?.get(nodeId) ?? []);
  };
  // Without the stop: a lost stream adds one, and the stream before this one
  // can have ended in its own.
  const outputLength = (row: Message) =>
    row.packets.filter((packet) => packet.obj.type !== "stop").length;
  const coversShownOutput = (nodes: Message[]) =>
    shownRows().every((shown) => {
      const node = nodes.find(({ nodeId }) => nodeId === shown.nodeId);
      return !node || outputLength(node) >= outputLength(shown);
    });
  const abortController = new AbortController();
  // Only a 404 means the stream has no buffer; a new stream can follow it.
  let streamUnavailable = false;
  let streamUnread = false;
  const progress: StreamReadProgress = { contentRead: false };
  try {
    for await (const batch of readStreamBatches({
      sessionId,
      stream,
      responses,
      signal: abortController.signal,
      progress,
      active: ownsStream,
      // A live browser_open start shows the Browser tab; a replayed one
      // does not
      onLivePacket: (packet) => {
        if (isBrowserOpenStart(packet.obj)) void openAgentBrowser(sessionId);
      },
    })) {
      if (batch.restoring) {
        pendingRestore = batch.nodes;
        continue;
      }
      pendingRestore = undefined;
      published = true;
      publishResponses(batch.nodes);
    }
  } catch (error) {
    if (error instanceof FetchError && error.status === 404)
      streamUnavailable = true;
    streamUnread = !progress.contentRead;
    console.error("Failed to resume in-flight run", { streamId, error });
  } finally {
    abortController.abort();
    try {
      // A lost tail must not discard earlier acknowledged cache batches, and a
      // replay that ended early must not remove shown output.
      if (pendingRestore && coversShownOutput(pendingRestore))
        publishResponses(pendingRestore);
      else if (!published && !streamUnavailable)
        // A stop in these rows is not from this stream, which can still run.
        publishResponses(
          shownRows()
            .filter((row) => row.packets.some(({ obj }) => obj.type === "stop"))
            .map((row) => ({ ...row, streamLost: true }))
        );
    } finally {
      releaseStreamReader(stream);
      resolveReaderFinished();
      void settleChatSession({
        sessionId,
        controller,
        errorMessage,
        mode,
        streamUnavailable,
        streamUnread,
      });
    }
  }
}

/** Whether a stream read got a complete batch with content. */
export interface StreamReadProgress {
  contentRead: boolean;
}

/** One complete batch of a stream: its rows and their replay cursor. */
export interface StreamBatch {
  nodes: Message[];
  /** The batch is part of the backlog that is not yet complete. */
  restoring: boolean;
}

interface ReadStreamBatchesOptions {
  sessionId: string;
  stream: ChatStream;
  /** Copies of the rows that the stream writes, in model-index order. An
   * error packet marks its row. */
  responses: Message[];
  signal: AbortSignal;
  progress: StreamReadProgress;
  /** A shared reader of a public chat, not its owner. */
  shared?: boolean;
  /** Checked before each packet; false ends the read. */
  active?: () => boolean;
  /** Each packet after the backlog, before it goes to its row. */
  onLivePacket?: (packet: Packet) => void;
}

/**
 * Reads a stream from the rows' replay cursor and gives each complete batch.
 * It routes each packet to its row by model index (`packetRecipient`) and
 * drops heartbeats and replay markers. A failed resume throws, a 404 as a
 * `FetchError`.
 */
export async function* readStreamBatches({
  sessionId,
  stream,
  responses,
  signal,
  progress,
  shared = false,
  active = () => true,
  onLivePacket,
}: ReadStreamBatchesOptions): AsyncGenerator<StreamBatch, void, unknown> {
  const streamId = stream.stream_id;
  const multiModel = responses.length > 1;
  const accumulated: Packet[][] = responses.map((response) => [
    ...response.packets,
  ]);
  let restoring = true;
  // Unread until a batch with content lands; a stream can send its first
  // cursor before its buffered packets.
  let contentSeen = false;
  const cursor =
    responses[0]!.replay?.streamId === streamId
      ? responses[0]!.replay.cursor
      : 0;
  for await (const rawPacket of shared
    ? resumeStream(sessionId, streamId, cursor, signal, { shared })
    : resumeStream(sessionId, streamId, cursor, signal)) {
    if (!active()) return;
    if ("next_cursor" in rawPacket) {
      if (rawPacket.stream_id !== streamId) {
        throw new Error("Replay cursor belongs to another response");
      }
      if (contentSeen) progress.contentRead = true;
      if (restoring) {
        responses.forEach((response, index) => {
          response.restoredPacketCount = accumulated[index]!.length;
        });
        restoring = !rawPacket.replay_complete;
      }
      // Store content and cursor together, only after a complete batch.
      const replay = { streamId, cursor: rawPacket.next_cursor };
      yield {
        nodes: responses.map((response, index) => ({
          ...response,
          packets: [...accumulated[index]!],
          packetCount: accumulated[index]!.length,
          replay,
        })),
        restoring,
      };
      continue;
    }
    if ("error" in rawPacket && rawPacket.error) {
      const details = "message_id" in rawPacket ? undefined : rawPacket.details;
      const errorModelIndex: unknown = details?.model_index;
      const node = !multiModel
        ? responses[0]
        : typeof errorModelIndex === "number"
          ? responses[errorModelIndex]
          : undefined;
      if (node) {
        // Keep the error on its reserved row through readiness retries.
        node.type = "error";
        node.errorMessage = rawPacket.error;
        if (!("message_id" in rawPacket)) {
          node.errorCode = rawPacket.error_code;
          node.stackTrace = rawPacket.stack_trace;
          node.isRetryable = rawPacket.is_retryable ?? true;
          node.errorDetails = details;
        }
        node.is_generating = false;
      }
    }
    if (!("obj" in rawPacket)) {
      continue;
    }
    const packet = rawPacket;
    // Heartbeats are liveness ticks for the ownership check above, and the
    // replay end marks a position. Neither is run state, so never render them.
    if (
      packet.obj.type === "chat_heartbeat" ||
      packet.obj.type === "replay_end"
    ) {
      continue;
    }
    contentSeen = true;
    if (!restoring) onLivePacket?.(packet);
    const recipient = packetRecipient(packet, responses.length);
    if (recipient === "all")
      for (const output of accumulated) output.push(packet);
    else if (recipient !== null) accumulated[recipient]!.push(packet);
  }
}

/** Waits one status poll interval, or less when `signal` aborts. */
function pause(signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, CHAT_STATUS_POLL_MS);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        resolve();
      },
      { once: true }
    );
  });
}

/**
 * Follows the running turn of a shared chat for a reader who is not its
 * owner. Each live batch of the turn's stream updates its rows (`liveTree`).
 * When the stream ends, the saved page replaces them. A turn without a stream
 * to read, or a stream that ended while the chat still runs, polls the page
 * until the chat is idle.
 */
export async function followSharedChat(
  first: BackendChatSession,
  signal: AbortSignal,
  show: (
    page: BackendChatSession,
    liveTree: Map<number, Message> | null
  ) => void
): Promise<void> {
  const sessionId = first.chat_session_id;
  let page = first;
  let liveTree: Map<number, Message> | null = null;
  // The last stream read, and whether it ended: a stop on each row, or a 404.
  let read: { streamId: number; ended: boolean } | null = null;
  // A page can name a stream that started after its `is_processing` read
  while (!signal.aborted && (page.is_processing || page.current_stream)) {
    const stream = page.current_stream ?? null;
    const sameStream = stream !== null && read?.streamId === stream.stream_id;
    const { messageTree, replayStream } = prepareSavedChat(
      processRawChatHistory(page.messages, page.packets),
      undefined,
      stream
    );
    const responses = replayStream
      ? streamResponses(messageTree, replayStream)?.map((response) => ({
          ...response,
        }))
      : undefined;
    const follow =
      replayStream !== null &&
      responses !== undefined &&
      !(sameStream && read?.ended);
    if (sameStream || !follow) await pause(signal);
    if (follow && !signal.aborted) {
      let ended = false;
      let latest: Message[] | undefined;
      let published = false;
      const publish = (nodes: Message[]) => {
        published = true;
        liveTree = new Map(messageTree);
        for (const node of nodes) liveTree.set(node.nodeId, node);
        show(page, liveTree);
      };
      try {
        for await (const batch of readStreamBatches({
          sessionId,
          stream: replayStream,
          responses,
          signal,
          progress: { contentRead: false },
          shared: true,
        })) {
          latest = batch.nodes;
          if (!batch.restoring) publish(batch.nodes);
        }
      } catch (error) {
        if (signal.aborted) return;
        ended = error instanceof FetchError && error.status === 404;
        console.error("Failed to follow shared chat", { sessionId, error });
      }
      if (signal.aborted) return;
      // A lost tail must not discard the batches that arrived.
      if (latest && !published) publish(latest);
      ended ||=
        latest?.every((node) =>
          node.packets.some((packet) => packet.obj.type === "stop")
        ) ?? false;
      read = { streamId: replayStream.stream_id, ended };
    }
    if (signal.aborted) return;
    try {
      page = await fetchSettledChatSession(sessionId, { shared: true });
    } catch (error) {
      console.error("Failed to refresh shared chat", { sessionId, error });
      continue;
    }
    if (signal.aborted) return;
    // The live rows stay until the page holds the end of their stream.
    if (
      !(page.is_processing || page.current_stream) ||
      page.current_stream?.stream_id !== read?.streamId
    )
      liveTree = null;
    show(page, liveTree);
  }
}

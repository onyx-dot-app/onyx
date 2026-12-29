import type { BackendChatSession, Message } from "@/app/app/types";
import { processRawChatHistory } from "@/app/app/services/lib";
import { getLatestMessageChain } from "@/app/app/services/messageTree";
import { CHAT_PAGE_SIZE, chatPageUrl } from "@/lib/chat/pageUrl";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  addLoadedPublishedFiles,
  cacheLoadedArtifactFiles,
  startChatLoad,
} from "@/lib/chat/publishedFiles";
import { fetchSettledChatSession } from "@/lib/chat/sessionReadiness";
import {
  NO_LOCAL_DECISIONS,
  readWaitingToolRequests,
} from "@/lib/chat/toolApprovals";
import type { ChatHistoryPage } from "@/lib/chat/types";
import { markCompactedResponses } from "@/lib/chat/contextCompaction";

/**
 * Keep loaded history when the latest page attaches to the selected branch.
 * The latest page holds every reply with a waiting approval or question card,
 * so a loaded older reply outside it that still shows one is stale; the older history is
 * then dropped and loads again on scroll.
 */
export function mergeLatestChatPage(
  page: BackendChatSession,
  current: ChatHistoryPage
): ChatHistoryPage {
  const saved = processRawChatHistory(page.messages, page.packets);
  const local = current.messageTree;
  const first = getLatestMessageChain(saved)[0];
  const localChain = getLatestMessageChain(local);
  if (
    first?.parentNodeId == null ||
    !localChain.some((message) => message.messageId === first.parentNodeId) ||
    readWaitingToolRequests(local, NO_LOCAL_DECISIONS).some(
      ({ response }) =>
        response.messageId != null && !saved.has(response.messageId)
    )
  ) {
    return {
      messageTree: saved,
      hasOlderMessages: page.has_older_messages ?? false,
    };
  }

  // Live nodes can still use temporary IDs; saved links use database IDs.
  const nodeIds = new Map(
    [...local].map(([id, message]) => [id, message.messageId ?? id])
  );
  const messageTree = new Map<number, Message>();
  for (const [id, message] of local) {
    const nodeId = nodeIds.get(id) ?? id;
    messageTree.set(nodeId, {
      ...message,
      nodeId,
      parentNodeId:
        message.parentNodeId === null
          ? null
          : (nodeIds.get(message.parentNodeId) ?? message.parentNodeId),
      childrenNodeIds: message.childrenNodeIds?.map(
        (child) => nodeIds.get(child) ?? child
      ),
      latestChildNodeId:
        message.latestChildNodeId == null
          ? message.latestChildNodeId
          : (nodeIds.get(message.latestChildNodeId) ??
            message.latestChildNodeId),
    });
  }
  for (const [id, message] of saved) messageTree.set(id, message);
  const parent = messageTree.get(first.parentNodeId);
  if (parent) {
    messageTree.set(parent.nodeId, {
      ...parent,
      childrenNodeIds: [
        ...new Set([...(parent.childrenNodeIds ?? []), first.nodeId]),
      ],
      latestChildNodeId: first.nodeId,
    });
  }
  return { messageTree, hasOlderMessages: current.hasOlderMessages };
}

/**
 * Loads the page of the current branch above the loaded messages and adds it
 * to the chat's message tree. Does nothing while a page is loading or when the
 * branch has no older messages.
 */
export async function loadOlderChatMessages(sessionId: string): Promise<void> {
  const store = useChatSessionStore.getState();
  const session = store.sessions.get(sessionId);
  if (!session?.hasOlderMessages || session.isLoadingOlderMessages) return;

  const oldest = getLatestMessageChain(session.messageTree)[0];
  if (oldest?.messageId === undefined || oldest.messageId === null) return;

  store.updateSessionData(sessionId, { isLoadingOlderMessages: true });
  const chatLoad = startChatLoad(session.messageTree);
  try {
    const response = await fetch(
      chatPageUrl(sessionId, { beforeMessageId: oldest.messageId })
    );
    if (!response.ok) {
      throw new Error(`Failed to load older messages: ${response.status}`);
    }
    const page: BackendChatSession = await response.json();

    // The chat may have been dropped from the store meanwhile.
    const current = useChatSessionStore.getState().sessions.get(sessionId);
    if (!current) return;

    // An empty page: the oldest loaded message is no longer on the server's
    // branch (it was switched elsewhere, for example in another tab). Load
    // that branch instead.
    if (page.messages.length === 0) {
      await reloadLatestChatPage(sessionId);
      // A reload that kept the same oldest message (it failed, or a newer
      // message arrived meanwhile) would ask for the same empty page again.
      const reloaded = useChatSessionStore.getState().sessions.get(sessionId);
      if (
        reloaded &&
        getLatestMessageChain(reloaded.messageTree)[0]?.messageId ===
          oldest.messageId
      ) {
        useChatSessionStore.getState().updateSessionData(sessionId, {
          hasOlderMessages: false,
          olderMessagesFailed: true,
        });
      }
      return;
    }

    const head = getLatestMessageChain(current.messageTree)[0];
    if (head?.messageId !== oldest.messageId) return;

    // Loaded messages win over the page's copies (the page repeats the
    // children of its last message, the first loaded ones among them).
    const olderMessages = processRawChatHistory(page.messages, page.packets);
    useChatSessionStore
      .getState()
      .updateSessionMessageTree(
        sessionId,
        new Map([...olderMessages, ...current.messageTree])
      );
    useChatSessionStore.getState().updateSessionData(sessionId, {
      hasOlderMessages: page.has_older_messages ?? false,
      loadedPublishedFiles: addLoadedPublishedFiles(
        current.loadedPublishedFiles,
        page,
        chatLoad
      ),
    });
  } catch (error) {
    console.error("Failed to load older chat messages", { sessionId, error });
    // Stop loading older pages, so a failing request does not repeat while
    // the loader stays in view. Reopening the chat tries again.
    if (useChatSessionStore.getState().sessions.has(sessionId)) {
      useChatSessionStore.getState().updateSessionData(sessionId, {
        hasOlderMessages: false,
        olderMessagesFailed: true,
      });
    }
  } finally {
    if (useChatSessionStore.getState().sessions.has(sessionId)) {
      useChatSessionStore
        .getState()
        .updateSessionData(sessionId, { isLoadingOlderMessages: false });
    }
  }
}

/**
 * Loads the chat's latest page and adds the server's list of the chat's
 * published files to the chat in the store. The message tree stays as it is.
 * Rejects when the page does not load.
 */
export async function reloadChatPublishedFiles(
  sessionId: string
): Promise<void> {
  const chatLoad = startChatLoad(
    useChatSessionStore.getState().sessions.get(sessionId)?.messageTree
  );
  const page = await fetchSettledChatSession(sessionId);
  const store = useChatSessionStore.getState();
  const session = store.sessions.get(sessionId);
  if (!session) return;
  cacheLoadedArtifactFiles(page, session.loadedPublishedFiles, chatLoad);
  store.updateSessionData(sessionId, {
    loadedPublishedFiles: addLoadedPublishedFiles(
      session.loadedPublishedFiles,
      page,
      chatLoad
    ),
  });
}

/**
 * Replaces the chat's message tree with the last page of its current branch,
 * for example after a switch to a branch whose messages are not loaded. Does
 * nothing if the latest message changed while the page loaded.
 */
export async function reloadLatestChatPage(sessionId: string): Promise<void> {
  const tailAtStart = latestMessageNodeId(sessionId);
  const chatLoad = startChatLoad(
    useChatSessionStore.getState().sessions.get(sessionId)?.messageTree
  );
  try {
    const response = await fetch(chatPageUrl(sessionId));
    if (!response.ok) {
      throw new Error(`Failed to reload the chat: ${response.status}`);
    }
    const page: BackendChatSession = await response.json();
    const store = useChatSessionStore.getState();
    // The latest message changed meanwhile (for example, a message was
    // sent): keep the chat. An older page merged above does not count.
    if (
      !store.sessions.has(sessionId) ||
      latestMessageNodeId(sessionId) !== tailAtStart
    ) {
      return;
    }

    store.applyLoadedSession(sessionId, page, chatLoad, {
      messageTree: processRawChatHistory(page.messages, page.packets),
      hasOlderMessages: page.has_older_messages ?? false,
    });
  } catch (error) {
    console.error("Failed to reload the chat", { sessionId, error });
  }
}

/**
 * Loads the chat's latest page and marks the loaded responses that compacted
 * since the chat loaded, as a background compaction of an idle chat does.
 * Nothing else in the chat changes. A failed load changes nothing: the next
 * check tries again. Returns whether the chat got its saved state.
 */
export async function loadCompactionMarks(sessionId: string): Promise<boolean> {
  try {
    const page = await fetchSettledChatSession(sessionId);
    const store = useChatSessionStore.getState();
    const session = store.sessions.get(sessionId);
    if (!session || session.chatState !== "input") return false;
    const messageTree = markCompactedResponses(
      session.messageTree,
      page.messages
    );
    if (messageTree !== session.messageTree)
      store.updateSessionMessageTree(sessionId, messageTree);
    return true;
  } catch (error) {
    console.warn("Could not check the chat for compaction", {
      sessionId,
      error,
    });
    return false;
  }
}

/** Node id of the last message of the chat's current branch. */
function latestMessageNodeId(sessionId: string): number | undefined {
  const tree = useChatSessionStore
    .getState()
    .sessions.get(sessionId)?.messageTree;
  return tree ? getLatestMessageChain(tree).at(-1)?.nodeId : undefined;
}

export { CHAT_PAGE_SIZE, chatPageUrl };

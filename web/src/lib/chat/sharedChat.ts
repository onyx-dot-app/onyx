import { createContext } from "react";
import { create } from "zustand";
import type { SharedChatStatus } from "@onyx-ai/shared/api";
import { routeWithQuery } from "@/lib/routes";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";

/**
 * The chat shows to a viewer who does not own it: a shared chat. The message
 * list and its controls read it to hide what only the owner does: feedback,
 * regenerate, retry, edit, version switch, the pick of a multi-model response
 * and the decision of an approval request or a question.
 */
export const SharedChatContext = createContext(false);

/** The query names a shared chat. An empty `sharedChatId` names none. */
export function namesSharedChat(query: string): boolean {
  return !!new URLSearchParams(query).get(SEARCH_PARAM_NAMES.SHARED_CHAT_ID);
}

/** The link that opens a chat's shared view, on this origin. */
export function sharedChatLink(chatSessionId: string): string {
  return `${window.location.origin}${routeWithQuery("/app", {
    [SEARCH_PARAM_NAMES.SHARED_CHAT_ID]: chatSessionId,
  })}`;
}

/** A shared chat the viewer opened. */
export interface OpenedSharedChat {
  id: string;
  title: string;
  /** When the chat last changed, as its row's time. */
  timeUpdated: string;
  /** It changed while the viewer was elsewhere, or the viewer marked it to
   *  come back to. Opening it clears the mark. */
  unread: boolean;
  /** Its owner's answer runs now. */
  running: boolean;
  /** The newest message the list knows of, from the status reads. */
  latestMessageId: number | null;
}

interface OpenedSharedChatsState {
  /** In the order the viewer first opened them. */
  chats: OpenedSharedChat[];
  /** Lists a chat the viewer opened, or updates its row. It is read now. */
  remember: (
    chat: Omit<OpenedSharedChat, "unread" | "latestMessageId">
  ) => void;
  setUnread: (id: string, unread: boolean) => void;
  /** The chats a status read found no longer shared, until one loads again. */
  gone: string[];
  /** Drops a chat that is no longer shared: its row goes, and its page
   *  shows as not found whatever its next read answers. */
  forget: (id: string) => void;
  /** The chat loaded again: it is shared once more. */
  restore: (id: string) => void;
  /**
   * Takes a read of the chat's status. A chat that is not `open` (shown now)
   * becomes unread when it got a message or its answer ended since the last
   * read; the open chat shows those itself.
   */
  observe: (id: string, status: SharedChatStatus, open: boolean) => void;
}

/**
 * The shared chats the viewer opened in this page load, for the sidebar's
 * Shared section. Kept in memory only: the server keeps no list of the
 * chats shared with a user, so a reload starts it empty.
 */
export const useOpenedSharedChats = create<OpenedSharedChatsState>((set) => ({
  chats: [],
  remember: (chat) =>
    set((state) => {
      const known = state.chats.find((other) => other.id === chat.id);
      if (!known)
        return {
          chats: [
            ...state.chats,
            { ...chat, unread: false, latestMessageId: null },
          ],
        };
      // The page the viewer sees says whether the answer runs: a status read
      // that ends it later then marks nothing. The status reads keep the
      // row's time once they start.
      const opened = {
        ...known,
        title: chat.title,
        running: chat.running,
        unread: false,
      };
      if (
        known.title === opened.title &&
        known.running === opened.running &&
        !known.unread
      )
        return state;
      return {
        chats: state.chats.map((other) =>
          other.id === chat.id ? opened : other
        ),
      };
    }),
  observe: (id, status, open) =>
    set((state) => {
      const known = state.chats.find((chat) => chat.id === id);
      if (!known) return state;
      const latestMessageId = status.latest_message_id ?? null;
      const changed =
        Date.parse(status.time_updated) > Date.parse(known.timeUpdated) ||
        (known.running && !status.is_processing) ||
        // A regeneration leaves the chat's time as it is
        (known.latestMessageId !== null &&
          latestMessageId !== null &&
          latestMessageId > known.latestMessageId);
      const next = {
        ...known,
        running: status.is_processing,
        latestMessageId,
        timeUpdated:
          Date.parse(status.time_updated) > Date.parse(known.timeUpdated)
            ? status.time_updated
            : known.timeUpdated,
        unread: known.unread || (changed && !open),
      };
      if (
        next.running === known.running &&
        next.timeUpdated === known.timeUpdated &&
        next.latestMessageId === known.latestMessageId &&
        next.unread === known.unread
      )
        return state;
      return {
        chats: state.chats.map((chat) => (chat.id === id ? next : chat)),
      };
    }),
  gone: [],
  forget: (id) =>
    set((state) => ({
      chats: state.chats.filter((chat) => chat.id !== id),
      gone: state.gone.includes(id) ? state.gone : [...state.gone, id],
    })),
  restore: (id) =>
    set((state) =>
      state.gone.includes(id)
        ? { gone: state.gone.filter((other) => other !== id) }
        : state
    ),
  setUnread: (id, unread) =>
    set((state) => ({
      chats: state.chats.map((chat) =>
        chat.id === id ? { ...chat, unread } : chat
      ),
    })),
}));

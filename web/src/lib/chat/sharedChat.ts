import { createContext } from "react";
import { create } from "zustand";
import { routeWithQuery } from "@/lib/routes";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";

/**
 * The chat shows to a viewer who does not own it: a shared chat. The message
 * list and its controls read it to hide what only the owner does: feedback,
 * regenerate, retry, edit, version switch, the pick of a multi-model response
 * and the decision of an approval request or a question.
 */
export const SharedChatContext = createContext(false);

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
  /** The viewer marked it to come back to. Opening it clears the mark. */
  unread: boolean;
}

interface OpenedSharedChatsState {
  /** In the order the viewer first opened them. */
  chats: OpenedSharedChat[];
  /** Lists a chat the viewer opened, or updates its row. It is read now. */
  remember: (chat: Omit<OpenedSharedChat, "unread">) => void;
  setUnread: (id: string, unread: boolean) => void;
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
      const opened = { ...chat, unread: false };
      const known = state.chats.find((other) => other.id === chat.id);
      if (!known) return { chats: [...state.chats, opened] };
      if (
        known.title === opened.title &&
        known.timeUpdated === opened.timeUpdated &&
        !known.unread
      )
        return state;
      return {
        chats: state.chats.map((other) =>
          other.id === chat.id ? opened : other
        ),
      };
    }),
  setUnread: (id, unread) =>
    set((state) => ({
      chats: state.chats.map((chat) =>
        chat.id === id ? { ...chat, unread } : chat
      ),
    })),
}));

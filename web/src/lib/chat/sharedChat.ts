import { createContext } from "react";
import { create } from "zustand";

/**
 * The chat shows to a viewer who does not own it: a shared chat. The message
 * list and its controls read it to hide what only the owner does: feedback,
 * regenerate, retry, edit, version switch, the pick of a multi-model response
 * and the decision of an approval request or a question.
 */
export const SharedChatContext = createContext(false);

/** A shared chat the viewer opened. */
export interface OpenedSharedChat {
  id: string;
  title: string;
}

interface OpenedSharedChatsState {
  /** In the order the viewer first opened them. */
  chats: OpenedSharedChat[];
  remember: (chat: OpenedSharedChat) => void;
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
      if (!known) return { chats: [...state.chats, chat] };
      if (known.title === chat.title) return state;
      return {
        chats: state.chats.map((other) =>
          other.id === chat.id ? chat : other
        ),
      };
    }),
}));

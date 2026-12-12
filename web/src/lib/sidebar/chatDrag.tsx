"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import type {
  Active,
  DragEndEvent,
  DragOverEvent,
  DragStartEvent,
  Over,
} from "@dnd-kit/core";
import { hasSortableData } from "@dnd-kit/sortable";
import type { ChatSession } from "@/app/app/types";
import type { Project } from "@/lib/projects/types";
import { DRAG_TYPES } from "@/lib/sidebar/constants";

/** How long a dropped chat waits for the server's lists to show its move. A
 *  move that fails or takes longer shows the server's lists as they are. */
const SETTLE_TTL_MS = 3000;

/** The id of a sidebar chat list: its drop target and its sortable context. */
export function chatListId(projectId: number | null | undefined): string {
  return projectId == null ? DRAG_TYPES.RECENTS : `project-${projectId}`;
}

/** A project's id from its chat list id; null for Recents. */
export function projectIdOfChatList(listId: string): number | null {
  if (!listId.startsWith("project-")) return null;
  const id = Number(listId.slice("project-".length));
  return Number.isInteger(id) ? id : null;
}

export function chatDragId(chatId: string): string {
  return `${DRAG_TYPES.CHAT}-${chatId}`;
}

/**
 * A chat being dragged, or dropped and waiting for the server's lists.
 * `to` is the list it shows in: the one under the pointer, or after a drop the
 * one it moves to; null keeps it in `from`.
 */
export interface ChatDragState {
  chat: ChatSession;
  from: string;
  to: string | null;
  dropped: boolean;
}

/** The list a drag entry sits in: a sortable row's context, or the list a
 *  drop target is. */
function listOf(entry: Active | Over | null): string | null {
  if (!entry) return null;
  if (hasSortableData(entry)) {
    return String(entry.data.current.sortable.containerId);
  }
  return String(entry.id);
}

function insertByRecency(
  chats: ChatSession[],
  chat: ChatSession
): ChatSession[] {
  const index = chats.findIndex(
    (other) => other.time_updated < chat.time_updated
  );
  if (index === -1) return [...chats, chat];
  return [...chats.slice(0, index), chat, ...chats.slice(index)];
}

const ChatDragContext = createContext<ChatDragState | null>(null);

export function ChatDragProvider({
  value,
  children,
}: {
  value: ChatDragState | null;
  children: ReactNode;
}) {
  return (
    <ChatDragContext.Provider value={value}>
      {children}
    </ChatDragContext.Provider>
  );
}

/**
 * A list's chats as the drag shows them: the dragged chat leaves the list it
 * came from while it is over another, and joins the one it is over at its
 * place by recency. The lists order chats by recency, so that place is where
 * it lands; sortable opens the gap under the pointer meanwhile.
 */
export function useChatList(
  listId: string,
  chats: ChatSession[]
): ChatSession[] {
  const drag = useContext(ChatDragContext);
  return useMemo(() => {
    if (!drag) return chats;
    const shownIn = drag.to ?? drag.from;
    const has = chats.some((chat) => chat.id === drag.chat.id);
    if (listId !== shownIn) {
      return has ? chats.filter((chat) => chat.id !== drag.chat.id) : chats;
    }
    return has ? chats : insertByRecency(chats, drag.chat);
  }, [drag, listId, chats]);
}

interface UseChatDragOptions {
  recents: ChatSession[];
  projects: Project[];
}

/** The sidebar's chat drag: its state for the lists, and the drag handlers. */
export function useChatDrag({ recents, projects }: UseChatDragOptions) {
  const [state, setState] = useState<ChatDragState | null>(null);

  const chatsOf = useCallback(
    (listId: string): ChatSession[] => {
      const projectId = projectIdOfChatList(listId);
      if (projectId === null) return recents;
      return projects.find((p) => p.id === projectId)?.chat_sessions ?? [];
    },
    [recents, projects]
  );

  const onDragStart = useCallback(
    (event: DragStartEvent) => {
      const from = listOf(event.active);
      if (from === null) return;
      const chat = chatsOf(from).find(
        (candidate) => chatDragId(candidate.id) === event.active.id
      );
      if (!chat) return;
      setState({ chat, from, to: null, dropped: false });
    },
    [chatsOf]
  );

  const onDragOver = useCallback((event: DragOverEvent) => {
    const to = listOf(event.over);
    setState((current) =>
      current && !current.dropped && current.to !== to
        ? { ...current, to }
        : current
    );
  }, []);

  /** The drop: the chat, where it came from and the list it was let go over. */
  const takeDrop = useCallback(
    (event: DragEndEvent) => {
      if (!state || state.dropped) return null;
      return { chat: state.chat, from: state.from, to: listOf(event.over) };
    },
    [state]
  );

  /** Where a dropped chat shows until the server's lists catch up: the list
   *  it moves to, or null to put it back where it was. */
  const settle = useCallback((to: string | null) => {
    setState((current) => {
      if (!current) return null;
      if (to === null || to === current.from) return null;
      return { ...current, to, dropped: true };
    });
  }, []);

  const cancel = useCallback(() => setState(null), []);

  // A dropped chat shows in its new list until the server's lists show it
  // there and not where it was, or until the wait runs out.
  useEffect(() => {
    if (!state?.dropped || state.to === null) return;
    const inTarget = chatsOf(state.to).some((c) => c.id === state.chat.id);
    const inSource = chatsOf(state.from).some((c) => c.id === state.chat.id);
    if (inTarget && !inSource) {
      setState(null);
      return;
    }
    const timer = setTimeout(() => setState(null), SETTLE_TTL_MS);
    return () => clearTimeout(timer);
  }, [state, chatsOf]);

  return { state, onDragStart, onDragOver, takeDrop, settle, cancel };
}

"use client";

import { useCallback, useMemo } from "react";
import {
  type AppMode,
  useQueryController,
} from "@/providers/QueryControllerProvider";
import { useUser } from "@/providers/UserProvider";
import useChatSessions from "@/hooks/useChatSessions";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useShownChats } from "@/lib/sidebar/chatDrag";
import { DRAG_TYPES } from "@/lib/sidebar/constants";
import {
  adjacentChatId,
  markRecentChatShortcutTarget,
  toggleModelPicker,
} from "@/lib/shortcuts/utils";

export interface ChatShortcutActions {
  newChat: () => void;
  toggleModelPicker: () => void;
  previousChat: () => void;
  nextChat: () => void;
  /** Opens the chat at `index` (0-based) in the sidebar's Recents list. */
  jumpToChat: (index: number) => void;
}

/**
 * Clears the query of the new session shown and returns its composer to the
 * saved mode. Away from a new session, it does nothing.
 */
export function useResetNewSession(): (mode?: AppMode) => void {
  const appPosition = useAppPosition();
  const { reset } = useQueryController();
  const { user } = useUser();
  const savedMode = user?.preferences?.default_app_mode?.toLowerCase();
  const defaultMode: AppMode =
    savedMode === "auto" || savedMode === "search" ? savedMode : "chat";
  return useCallback(
    (mode?: AppMode) => {
      if (!appPosition.isNewSession()) return;
      reset(mode ?? defaultMode);
    },
    [appPosition, defaultMode, reset]
  );
}

/** The actions behind the chat shortcuts. */
export function useChatShortcutActions(): ChatShortcutActions {
  const appPosition = useAppPosition();
  const { recentChatSessions: chatSessions } = useChatSessions();
  // The chats in the order Recents shows them, also while a drag or a move
  // changes that order, so a shortcut opens the chat its label is on.
  const shownChats = useShownChats(DRAG_TYPES.RECENTS, chatSessions);
  const resetNewSession = useResetNewSession();

  return useMemo(() => {
    const chatIds = shownChats.map((session) => session.id);
    function openChat(chatId: string | null | undefined) {
      if (!chatId || chatId === appPosition.chat()) return;
      markRecentChatShortcutTarget(chatId);
      appPosition.openChat(chatId);
    }
    return {
      newChat: () => {
        resetNewSession();
        appPosition.openNewSession();
      },
      toggleModelPicker,
      previousChat: () =>
        openChat(adjacentChatId(chatIds, appPosition.chat(), -1)),
      nextChat: () => openChat(adjacentChatId(chatIds, appPosition.chat(), 1)),
      jumpToChat: (index) => openChat(chatIds[index]),
    };
  }, [appPosition, shownChats, resetNewSession]);
}

"use client";

import React from "react";
import { toast } from "@opal/layouts";
import { ChatSession } from "@/app/app/types";
import { DEFAULT_AGENT_ID } from "@/lib/constants";
import { LOCAL_STORAGE_KEYS } from "@/lib/sidebar/constants";
import { SCHEDULED_TASKS_PATH } from "@/lib/scheduledTasks/paths";

/** Parameters shared by move-operation helpers. */
export interface MoveOperationParams {
  chatSession: ChatSession;
  targetProjectId: number;
  refreshChatSessions: () => Promise<any>;
  refreshCurrentProjectDetails: () => Promise<any>;
  fetchProjects: () => Promise<any>;
  currentProjectId: number | null;
}

/**
 * Returns `true` when the "move to project" confirmation modal should be shown
 * for the given chat session.
 *
 * The modal is suppressed when the user has previously checked "don't show
 * again" (stored in localStorage) or when the chat is already using the
 * default agent (persona_id === DEFAULT_AGENT_ID), in which case switching
 * projects has no agent-specific implications to warn about.
 */
export const shouldShowMoveModal = (chatSession: ChatSession): boolean => {
  const hideModal =
    typeof window !== "undefined" &&
    window.localStorage.getItem(
      LOCAL_STORAGE_KEYS.HIDE_MOVE_CUSTOM_AGENT_MODAL
    ) === "true";

  return !hideModal && chatSession.persona_id !== DEFAULT_AGENT_ID;
};

/** Displays a red error toast with the given message. */
export const showErrorNotification = (message: string) => {
  toast.error(message);
};

function escapeRegex(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Wraps matched substrings of `text` in `<span className="text-text-05">` for
 * highlighting. Unmatched segments are returned as plain strings. Returns the
 * original string unchanged when `query` is empty or produces no match.
 */
export function highlightMatch(text: string, query: string): React.ReactNode {
  if (!query.trim()) return text;

  const escapedQuery = escapeRegex(query.trim());
  const regex = new RegExp(`(${escapedQuery})`, "gi");
  const parts = text.split(regex);

  if (parts.length === 1) return text;

  return parts.map((part, i) =>
    i % 2 === 1
      ? React.createElement("span", { key: i, className: "text-text-05" }, part)
      : React.createElement(React.Fragment, { key: i }, part)
  );
}

/** A window of the app rail. Each window has its own sidebar. */
export const SIDEBAR_WINDOWS = [
  "chat",
  "agents",
  "scheduled",
  "customize",
  "settings",
  "admin",
] as const;

export type SidebarWindow = (typeof SIDEBAR_WINDOWS)[number];

function isUnder(pathname: string, base: string): boolean {
  return pathname === base || pathname.startsWith(`${base}/`);
}

/** Whether a path is a page of the app or of the admin panel, which have the
 * rail and the sidebar beside them. */
export function hasSidebar(pathname: string): boolean {
  return (
    isUnder(pathname, "/app") ||
    isUnder(pathname, "/admin") ||
    isUnder(pathname, "/ee/admin")
  );
}

/** The rail window a path belongs to. Paths outside the others are Chat. */
export function sidebarWindow(pathname: string): SidebarWindow {
  if (isUnder(pathname, "/admin") || isUnder(pathname, "/ee/admin"))
    return "admin";
  if (isUnder(pathname, "/app/agents")) return "agents";
  if (isUnder(pathname, SCHEDULED_TASKS_PATH)) return "scheduled";
  if (isUnder(pathname, "/app/customize")) return "customize";
  if (isUnder(pathname, "/app/settings")) return "settings";
  return "chat";
}

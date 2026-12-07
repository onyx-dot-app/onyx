"use client";

import { useMemo } from "react";
import type { Route } from "next";
import {
  type LinkProps,
  type Navigation,
  type NavigationOptions,
  useNavigation,
  usePathname,
  useSearchParams,
} from "@opal/navigation";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { routeWithQuery } from "@/lib/routes";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";

let newSessionNavigation = 0;
const newSessionListeners = new Set<() => void>();

export function subscribeNewSessionNavigation(listener: () => void) {
  newSessionListeners.add(listener);
  return () => {
    newSessionListeners.delete(listener);
  };
}

export function getNewSessionNavigation(): number {
  return newSessionNavigation;
}

type AppPositionType =
  | { location: "chat"; id: string; scheduledTaskId?: string }
  | { location: "agent" | "project"; id: number }
  | {
      location:
        | "more-agents"
        | "new-session"
        | "user-settings"
        | "shared-chat"
        | "customize"
        | "scheduled-tasks";
    };

/** A row id, or null for a parameter that is absent or is not one. */
function rowId(raw: string | null): number | null {
  if (raw === null) return null;
  const parsed = Number(raw);
  return Number.isInteger(parsed) ? parsed : null;
}

/**
 * Which pathname and which parameter name each location lives at.
 *
 * The mirror of the derivation at the bottom of this file, so reading a
 * position and going to one cannot drift apart: they are the same knowledge,
 * stated once in each direction.
 */
function hrefFor(value: AppPositionType): Route {
  switch (value.location) {
    case "chat":
      return routeWithQuery("/app", {
        [SEARCH_PARAM_NAMES.CHAT_ID]: value.id,
        [SEARCH_PARAM_NAMES.SCHEDULED_TASK_ID]: value.scheduledTaskId,
      });
    case "agent":
      return routeWithQuery("/app", {
        [SEARCH_PARAM_NAMES.AGENT_ID]: value.id,
      });
    case "project":
      return routeWithQuery("/app", {
        [SEARCH_PARAM_NAMES.PROJECT_ID]: value.id,
      });
    case "more-agents":
      return "/app/agents";
    case "customize":
      return "/app/customize";
    case "scheduled-tasks":
      return "/app/scheduled-tasks";
    case "user-settings":
      return "/app/settings";
    case "shared-chat":
    case "new-session":
      return "/app";
  }
}

/** Every /app position renders its query on the client, so `go` is shallow. */
type AppNavigationOptions = Omit<NavigationOptions, "shallow">;

class AppPosition {
  constructor(
    private value: AppPositionType,
    private navigation: Navigation
  ) {}

  /**
   * Where this position lives, for a link rather than a click. An anchor keeps
   * middle-click and open-in-new-tab, which a navigation method cannot.
   */
  href(): Route {
    return hrefFor(this.value);
  }

  openChat(chatSessionId: string, options?: AppNavigationOptions) {
    this.go({ location: "chat", id: chatSessionId }, options);
  }

  /** A scheduled run's chat, shown in the Scheduled window. */
  openScheduledRun(
    scheduledTaskId: string,
    chatSessionId: string,
    options?: AppNavigationOptions
  ) {
    this.go({ location: "chat", id: chatSessionId, scheduledTaskId }, options);
  }

  openAgent(agentId: number, options?: AppNavigationOptions) {
    this.go({ location: "agent", id: agentId }, options);
  }

  openProject(projectId: number, options?: AppNavigationOptions) {
    this.go({ location: "project", id: projectId }, options);
  }

  openNewSession(options?: AppNavigationOptions) {
    this.leaveSentChat();
    this.go({ location: "new-session" }, options);
  }

  linkToChat(chatSessionId: string): AppLinkProps {
    return this.linkTo({ location: "chat", id: chatSessionId });
  }

  linkToAgent(agentId: number): AppLinkProps {
    return this.linkTo({ location: "agent", id: agentId });
  }

  linkToProject(projectId: number): AppLinkProps {
    return this.linkTo({ location: "project", id: projectId });
  }

  linkToNewSession(): AppLinkProps {
    const link = this.linkTo({ location: "new-session" });
    return {
      href: link.href,
      onClick: (event) => {
        const handledBefore = event.defaultPrevented;
        link.onClick(event);
        if (!handledBefore && event.defaultPrevented) this.leaveSentChat();
      },
    };
  }

  /**
   * A send from a new session makes its chat current before the page renders
   * the chat's URL. A switch back to a new session in that gap renders no
   * change, so the page never clears the chat; this clears it.
   */
  private leaveSentChat() {
    newSessionNavigation++;
    for (const listener of newSessionListeners) listener();
    if (this.isNewSession() || this.isProject())
      useChatSessionStore.getState().setCurrentSession(null);
  }

  private linkTo(value: AppPositionType): AppLinkProps {
    return this.navigation.linkTo(hrefFor(value), { shallow: true });
  }

  private go(value: AppPositionType, options?: AppNavigationOptions) {
    this.navigation.go(hrefFor(value), { ...options, shallow: true });
  }

  /**
   * The id of whatever this position names, or null.
   *
   * One accessor per location rather than a predicate plus an untyped `getId`.
   * The pair made every caller ask two questions to get one answer, and nothing
   * stopped it asking the second without the first — reading a chat id while
   * standing in a project type-checked fine.
   */
  agent(): number | null {
    return this.value.location === "agent" ? this.value.id : null;
  }

  project(): number | null {
    return this.value.location === "project" ? this.value.id : null;
  }

  chat(): string | null {
    return this.value.location === "chat" ? this.value.id : null;
  }

  /** The scheduled task whose run the open chat is, or null. */
  scheduledRunTask(): string | null {
    return this.value.location === "chat"
      ? (this.value.scheduledTaskId ?? null)
      : null;
  }

  isAgent(): boolean {
    return this.agent() !== null;
  }

  isProject(): boolean {
    return this.project() !== null;
  }

  isChat(): boolean {
    return this.chat() !== null;
  }

  isSharedChat(): boolean {
    return this.value.location === "shared-chat";
  }

  isNewSession(): boolean {
    return this.value.location === "new-session";
  }

  isMoreAgents(): boolean {
    return this.value.location === "more-agents";
  }

  isCustomize(): boolean {
    return this.value.location === "customize";
  }

  isUserSettings(): boolean {
    return this.value.location === "user-settings";
  }

  /**
   * True while the user reads a conversation, either their own or a shared one.
   *
   * `useAppDocumentTitle` uses this to decide when the chat name belongs in
   * the document title. `AppPage` uses it to decide when the sources panel may
   * stay open — there the shared arm changes nothing, because shared chats
   * render through `SharedChatDisplay`, which has no sources panel.
   */
  isChattable(): boolean {
    return this.isChat() || this.isSharedChat();
  }

  /**
   * True when the active agent's sidebar tab must look selected.
   *
   * The tab highlights in more cases than an explicit click on it. Two
   * examples:
   *
   * - You are in a chat that started with `Agent XYZ`. The chat tab *and* the
   *   `Agent XYZ` tab both highlight.
   * - "Always Start with an Agent" is on (Admin -> Chat Preferences -> Advanced
   *   Options). You open "New Session" (`/app`), which resolves to an agent
   *   because no default chat exists. The new-session tab *and* that agent's
   *   tab both highlight.
   */
  isAgentTabHighlightable(): boolean {
    return (
      this.isAgent() ||
      this.isNewSession() ||
      this.isChat() ||
      this.isSharedChat()
    );
  }
}

/** Props for a link to an app position; see `AppPosition.linkToChat`. */
export type AppLinkProps = LinkProps;

export function useAppPosition(): AppPosition {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const navigation = useNavigation();

  const chatId = searchParams.get(SEARCH_PARAM_NAMES.CHAT_ID);
  const scheduledTaskId =
    searchParams.get(SEARCH_PARAM_NAMES.SCHEDULED_TASK_ID) ?? undefined;
  const agentId = rowId(searchParams.get(SEARCH_PARAM_NAMES.AGENT_ID));
  const projectId = rowId(searchParams.get(SEARCH_PARAM_NAMES.PROJECT_ID));

  return useMemo(() => {
    if (pathname.startsWith("/app/shared/")) {
      return new AppPosition({ location: "shared-chat" }, navigation);
    }
    if (pathname.startsWith("/app/settings")) {
      return new AppPosition({ location: "user-settings" }, navigation);
    }
    if (
      pathname === "/app/customize" ||
      pathname.startsWith("/app/customize/")
    ) {
      return new AppPosition({ location: "customize" }, navigation);
    }
    if (
      pathname === "/app/scheduled-tasks" ||
      pathname.startsWith("/app/scheduled-tasks/")
    ) {
      return new AppPosition({ location: "scheduled-tasks" }, navigation);
    }
    if (pathname.startsWith("/app/agents")) {
      return new AppPosition({ location: "more-agents" }, navigation);
    }
    if (chatId)
      return new AppPosition(
        { location: "chat", id: chatId, scheduledTaskId },
        navigation
      );
    if (agentId)
      return new AppPosition({ location: "agent", id: agentId }, navigation);
    if (projectId) {
      return new AppPosition(
        { location: "project", id: projectId },
        navigation
      );
    }
    return new AppPosition({ location: "new-session" }, navigation);
  }, [pathname, chatId, scheduledTaskId, agentId, projectId, navigation]);
}

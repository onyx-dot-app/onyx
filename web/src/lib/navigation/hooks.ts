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
import { sidebarWindow } from "@/lib/sidebar/utils";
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

// "AppPosition" is where in the main application the user currently is. It is
// derived from the URL and nothing else, so any flow that needs to put the user
// somewhere — or to know where they are — states it as a URL and reads it back
// here, rather than keeping a second copy of the answer in component state.

type AppPositionType =
  // Chat ids are opaque; agent and project ids are rows.
  // `artifactId` opens one of the chat's files in the right panel.
  | {
      location: "chat";
      id: string;
      scheduledTaskId?: string;
      artifactId?: string;
    }
  | { location: "agent" | "project"; id: number }
  // A prompt fills the new session's input without sending it, and
  // `artifactId` opens a file in its right panel.
  | {
      location: "new-session";
      userPrompt?: string;
      artifactId?: string;
    }
  // A chat someone shared, opened read-only.
  | { location: "shared-chat"; id: string }
  | {
      location:
        | "more-agents"
        | "user-settings"
        | "customize"
        | "automations"
        | "library";
    }
  // The admin panel, which is not a page of the app. The URL names it from
  // the click, while the app's chrome is still mounted.
  | { location: "admin" };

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
        [SEARCH_PARAM_NAMES.ARTIFACT_ID]: value.artifactId,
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
    case "automations":
      return "/app/automations";
    case "library":
      return "/app/library";
    case "user-settings":
      return "/app/settings";
    case "admin":
      // The panel's first page. The rail's link gives the first page that
      // the user may open (`useWindowHomes`).
      return "/admin/ai-providers";
    case "new-session":
      return value.userPrompt === undefined && value.artifactId === undefined
        ? "/app"
        : routeWithQuery("/app", {
            [SEARCH_PARAM_NAMES.USER_PROMPT]: value.userPrompt,
            [SEARCH_PARAM_NAMES.ARTIFACT_ID]: value.artifactId,
          });
    case "shared-chat":
      return routeWithQuery("/app", {
        [SEARCH_PARAM_NAMES.SHARED_CHAT_ID]: value.id,
      });
  }
}

/** Every /app position renders its query on the client, so `go` is shallow. */
type AppNavigationOptions = Omit<NavigationOptions, "shallow">;

export class AppPosition {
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

  // # NOTE (@raunakab):
  // ## Going somewhere
  //
  // Reading is what this position is; the methods below are where the user
  // could go next, which is why they are verbs. Naming them after the location
  // alone would make `chat()` mean the current chat with no argument and a
  // different chat with one — the same word for a question and a command.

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

  // ## Linking somewhere
  //
  // A link to a position: its `href` (so a new tab or a copied link still
  // works) and a click handler that sends a plain click through `go`, so it
  // switches at once instead of waiting on a server render. Spread both onto
  // the link; a caller with its own click handling calls `onClick` first.

  linkToChat(chatSessionId: string, artifactId?: string): AppLinkProps {
    return this.linkTo({ location: "chat", id: chatSessionId, artifactId });
  }

  linkToSharedChat(chatSessionId: string): AppLinkProps {
    return this.linkTo({ location: "shared-chat", id: chatSessionId });
  }

  linkToAgent(agentId: number): AppLinkProps {
    return this.linkTo({ location: "agent", id: agentId });
  }

  linkToProject(projectId: number): AppLinkProps {
    return this.linkTo({ location: "project", id: projectId });
  }

  linkToNewSession(userPrompt?: string, artifactId?: string): AppLinkProps {
    const link = this.linkTo({
      location: "new-session",
      userPrompt,
      artifactId,
    });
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
    // Within /app only the query changes, and the page renders it on the
    // client, so writing the URL is the whole switch.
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

  /** The shared chat that shows, or null. */
  sharedChat(): string | null {
    return this.value.location === "shared-chat" ? this.value.id : null;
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

  // # NOTE (@raunakab):
  // ## Composite questions
  //
  // Some call-sites ask the same question about several positions at once.
  // Each helper below names that question. The list then lives here instead of
  // being spelled out, and drifting, at each call-site.

  /**
   * True while the user reads a conversation, either their own or a shared one.
   *
   * `useAppDocumentTitle` uses this to decide when the chat name belongs in
   * the document title. `AppPage` uses it to decide when the sources panel may
   * stay open — there the shared arm changes nothing, because shared chats
   * render through `SharedAppPage`, which has no sources panel.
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

  /**
   * True on a page built around a chat composer: a chat, a new session, an
   * agent's or a project's chat, or a shared chat. In the playground's
   * read-only week these stay as they are; the composer locks itself.
   */
  isChatSurface(): boolean {
    return this.isAgentTabHighlightable() || this.isProject();
  }
}

/** Props for a link to an app position; see `AppPosition.linkToChat`. */
export type AppLinkProps = LinkProps;

/** The position that a URL names. */
export function appPositionOf(
  pathname: string,
  searchParams: URLSearchParams
): AppPositionType {
  if (sidebarWindow(pathname) === "admin") return { location: "admin" };
  if (pathname.startsWith("/app/settings")) {
    return { location: "user-settings" };
  }
  if (pathname === "/app/customize" || pathname.startsWith("/app/customize/")) {
    return { location: "customize" };
  }
  if (
    pathname === "/app/automations" ||
    pathname.startsWith("/app/automations/")
  ) {
    return { location: "automations" };
  }
  if (pathname === "/app/library" || pathname.startsWith("/app/library/")) {
    return { location: "library" };
  }
  if (pathname.startsWith("/app/agents")) return { location: "more-agents" };
  const sharedChatId = searchParams.get(SEARCH_PARAM_NAMES.SHARED_CHAT_ID);
  if (sharedChatId) return { location: "shared-chat", id: sharedChatId };
  const chatId = searchParams.get(SEARCH_PARAM_NAMES.CHAT_ID);
  const scheduledTaskId =
    searchParams.get(SEARCH_PARAM_NAMES.SCHEDULED_TASK_ID) ?? undefined;
  // Text that is not a row id names nothing, and reads the same as the
  // parameter being absent.
  const agentId = rowId(searchParams.get(SEARCH_PARAM_NAMES.AGENT_ID));
  const projectId = rowId(searchParams.get(SEARCH_PARAM_NAMES.PROJECT_ID));
  if (chatId) return { location: "chat", id: chatId, scheduledTaskId };
  if (agentId) return { location: "agent", id: agentId };
  if (projectId) return { location: "project", id: projectId };
  return { location: "new-session" };
}

function usePositionAt(
  pathname: string,
  searchParams: URLSearchParams
): AppPosition {
  const navigation = useNavigation();
  // AppPosition is immutable, so the same URL gives the same instance.
  const key = JSON.stringify(appPositionOf(pathname, searchParams));
  return useMemo(
    () => new AppPosition(JSON.parse(key), navigation),
    [key, navigation]
  );
}

/** The position that the URL names, in the frame of the click that wrote it. */
export function useAppPosition(): AppPosition {
  return usePositionAt(usePathname(), useSearchParams());
}

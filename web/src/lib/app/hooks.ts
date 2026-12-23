"use client";

import { usePathname } from "@opal/navigation";
import { useEffect, useLayoutEffect, useSyncExternalStore } from "react";
import { useTranslations } from "next-intl";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useSettings } from "@/lib/settings/hooks";
import useChatSessions from "@/hooks/useChatSessions";
import { useCurrentSessionPersonaId } from "@/app/app/stores/useChatSessionStore";
import { useActiveAgent, useAgents } from "@/lib/agents/hooks";
import { SEARCH_TOOL_ID, WEB_SEARCH_TOOL_ID } from "@/lib/tools/constants";

export function useCustomFooterContent(): string {
  const settings = useSettings();
  const t = useTranslations("common.appFooter");
  return (
    settings.enterprise?.custom_lower_disclaimer_content ||
    `[Onyx ${settings.version ?? "dev"}](https://www.onyx.app/) - ${t("slogan")}`
  );
}

export function useAppDocumentTitle(): void {
  const appPosition = useAppPosition();
  const { appName } = useSettings();
  const { currentChatSession } = useChatSessions();
  const sharedChat = appPosition.isSharedChat();
  useLayoutEffect(() => {
    // A shared chat names its own tab (`useSharedChatDocumentTitle`)
    if (sharedChat) return;
    const appendChatNameToDocumentTitle =
      appPosition.isChattable() && currentChatSession?.name;
    document.title = appendChatNameToDocumentTitle
      ? `${currentChatSession.name} | ${appName}`
      : appName;
  }, [currentChatSession?.name, appName, appPosition, sharedChat]);
}

/**
 * The tab's title on a shared chat: the chat's name marked as shared, then
 * the app's name, as a chat's own tab reads. `label` is the marked name.
 */
export function useSharedChatDocumentTitle(label: string | null): void {
  const { appName } = useSettings();
  // The page can stay mounted while another position shows and names the
  // tab: on the way back the title is set again.
  const shown = useAppPosition().isSharedChat();
  useLayoutEffect(() => {
    if (!shown) return;
    document.title = label ? `${label} | ${appName}` : appName;
  }, [label, appName, shown]);
}

/**
 * Names an app page in the browser tab, as `useAppDocumentTitle` names a
 * chat. A passive effect, so it runs after that layout effect of `AppChrome`.
 * `null` leaves the title alone, e.g. while the page loads.
 */
export function usePageDocumentTitle(title: string | null): void {
  const { appName } = useSettings();
  useEffect(() => {
    if (title) document.title = `${title} | ${appName}`;
  }, [title, appName]);
}

export function useAdminDocumentTitle(): void {
  const pathname = usePathname();
  const { appName } = useSettings();
  useLayoutEffect(() => {
    document.title = `Admin | ${appName}`;
  }, [pathname, appName]);
}

/**
 * True when the agent answering in this session can cite sources, through
 * internal search or web search.
 *
 * Inside a session the answer comes from that session's own agent, with no
 * fallback. A deleted or inaccessible agent resolves to nothing and reads as
 * false, so the sources panel goes away instead of describing a different
 * agent. {@link useActiveAgent} cannot be used here because it falls through
 * to the Assistant, then to pins, when the session's agent does not resolve.
 *
 * The id comes from the store, not from {@link useChatSessions}: that hook
 * pages 50 sessions at a time, so an older chat is absent from its list and
 * would read as "no session at all".
 *
 * Before a session exists, the active agent is the one about to answer.
 *
 * Returns null while the agent list loads. An empty list means "not known
 * yet", never "cannot retrieve", and a caller that acts on the difference
 * must wait rather than read a premature false.
 */
export function useChatSessionSupportsRetrieval(): boolean | null {
  const { agents, isLoading: isLoadingAgents } = useAgents();
  const sessionPersonaId = useCurrentSessionPersonaId();
  const activeAgent = useActiveAgent();

  // A failed fetch also leaves the list empty, with the loading flag already
  // down. Both cases read as "not known yet", so neither reports a false.
  if (isLoadingAgents || agents.length === 0) return null;

  const agent =
    sessionPersonaId === null
      ? activeAgent
      : agents.find((candidate) => candidate.id === sessionPersonaId);

  return (agent?.tools ?? []).some(
    (tool) =>
      tool.in_code_tool_id &&
      [SEARCH_TOOL_ID, WEB_SEARCH_TOOL_ID].includes(tool.in_code_tool_id)
  );
}

export function subscribeToNothing(): () => void {
  return () => {};
}

/** This instance's URL (the page's origin); null while rendering on the server. */
export function useInstanceUrl(): string | null {
  return useSyncExternalStore(
    subscribeToNothing,
    () => window.location.origin,
    () => null
  );
}

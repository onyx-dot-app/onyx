"use client";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useSeedRows, useSeeds } from "@/lib/dev/hooks";

import { usePathname } from "@opal/navigation";
import { useTranslations } from "next-intl";
import { useIncognitoOptional } from "@/providers/IncognitoProvider";
import useSWR, { useSWRConfig } from "swr";
import { useState, useEffect, useMemo, useCallback, useRef } from "react";
import { create } from "zustand";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  DefaultAssistantConfiguration,
  AgentLabel,
  FullAgent,
  MinimalAgent,
  Agent,
  PaginatedAgentsResponse,
} from "@/lib/agents/types";
import type { AgentUserState } from "@onyx-ai/shared/api";
import { toast } from "@opal/layouts";
import { errorHandlingFetcher, parseErrorDetail } from "@/lib/fetcher";
import { buildApiPath } from "@/lib/urlBuilder";
import { pinAgents, setAgentEnabled } from "@/lib/agents/svc";
import type { ChatSession } from "@/app/app/types";
import { useUser } from "@/providers/UserProvider";
import type { UserResolution } from "@/providers/UserProvider";
import {
  subscribeNewSessionNavigation,
  useAppPosition,
} from "@/lib/navigation/hooks";
import { useActiveProject } from "@/lib/projects/hooks";
import { DEFAULT_AGENT_ID } from "@/lib/constants";
import { useSettings } from "@/lib/settings/hooks";
import useChatSessions from "@/hooks/useChatSessions";

import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";

/**
 * Fetches the full list of agents visible to the current user.
 * Results are deduplicated for 60 s and not revalidated on focus to avoid
 * redundant round-trips across the app.
 */
export function useAgents({ includeExamples = false } = {}) {
  const { data, error, isLoading, mutate } = useSWR<MinimalAgent[]>(
    SWR_KEYS.agents,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      revalidateIfStale: false,
      dedupingInterval: 60000,
    }
  );

  const seeds = useSeeds();
  return {
    agents: useSeedRows(data, includeExamples ? seeds.agents : undefined) ?? [],
    isLoading,
    error,
    refresh: mutate,
  };
}

/**
 * Fetches a single agent by ID. Passing null skips the request entirely,
 * which is useful when the agent ID isn't known yet.
 */
export function useAgent(agentId: number | null) {
  const { data, error, isLoading, mutate } = useSWR<FullAgent, Error>(
    agentId ? SWR_KEYS.agent(agentId) : null,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      revalidateIfStale: false,
      dedupingInterval: 60000,
    }
  );

  return {
    agent: data ?? null,
    isLoading,
    error,
    refresh: mutate,
  };
}

/**
 * Fetches agents for the admin panel. Supports optional server-side
 * pagination — when pageNum and pageSize are both provided, the response is
 * paginated and totalItems reflects the full count; otherwise all agents are
 * returned in a flat array.
 */
export function useAdminAgents(
  includeDeleted = false,
  getEditable = false,
  includeDefault = false,
  pageNum?: number,
  pageSize?: number
) {
  const usePagination = pageNum !== undefined && pageSize !== undefined;

  const url = usePagination
    ? buildApiPath(SWR_KEYS.adminAgents, {
        include_deleted: includeDeleted,
        get_editable: getEditable,
        include_default: includeDefault,
        page_num: pageNum,
        page_size: pageSize,
      })
    : buildApiPath(SWR_KEYS.adminPersona, {
        include_deleted: includeDeleted,
        get_editable: getEditable,
      });

  const { data, error, isLoading, mutate } = useSWR<
    Agent[] | PaginatedAgentsResponse
  >(url, errorHandlingFetcher);

  const agents =
    data === undefined ? [] : Array.isArray(data) ? data : data.items;

  const totalItems =
    data !== undefined && !Array.isArray(data)
      ? data.total_items
      : agents.length;

  return { agents, totalItems, error, isLoading, refresh: mutate };
}

/** Each agent the user can add, by id, with whether it is on for the user
 * (added, Required, or On by default and not turned off). */
export function useAgentStates() {
  const { data, error, isLoading, mutate } = useSWR<AgentUserState[], Error>(
    SWR_KEYS.agentStates,
    errorHandlingFetcher,
    { revalidateOnFocus: false }
  );
  const states = useMemo(
    () => new Map((data ?? []).map((state) => [state.persona_id, state])),
    [data]
  );
  return { states, error, isLoading, refresh: mutate };
}

/** Add and Disable of agents for the user. Disable also unpins the agent,
 * so the user is read again after it. */
export function useAgentEnablement() {
  const t = useTranslations("agents");
  const { refresh } = useAgentStates();
  const { refreshUser } = useUser();
  const [pending, setPending] = useState<ReadonlySet<number>>(new Set());
  const setEnabled = useCallback(
    async (agent: MinimalAgent, enabled: boolean) => {
      setPending((ids) => new Set(ids).add(agent.id));
      try {
        await setAgentEnabled(agent.id, enabled);
        await Promise.all([refresh(), enabled ? null : refreshUser()]);
      } catch (error) {
        toast.error(
          error instanceof Error
            ? error.message
            : t("card.enableFailed.message")
        );
      } finally {
        setPending((ids) => {
          const next = new Set(ids);
          next.delete(agent.id);
          return next;
        });
      }
    },
    [refresh, refreshUser, t]
  );
  return {
    setEnabled,
    isPending: (agentId: number) => pending.has(agentId),
  };
}

/**
 * The agents pinned to the sidebar, and the writes that reorder or toggle them.
 *
 * A user with no pins has none — there is no featured-agent fallback here.
 * Featured agents reach a new user by seeding their pins at account creation,
 * server-side, so by the time this reads them they are ordinary pins.
 *
 * Writes apply locally before the server confirms. That optimistic copy lives
 * per hook instance rather than in shared state, so between a toggle and the
 * user refresh that follows it, two components calling this hook can briefly
 * disagree about what is pinned.
 */
export function usePinnedAgents() {
  const { user, userResolution, refreshUser } = useUser();
  const { agents, isLoading: isLoadingAgents } = useAgents();
  const { mutate } = useSWRConfig();

  const [localPinnedAgents, setLocalPinnedAgents] = useState<MinimalAgent[]>(
    []
  );

  const serverPinnedAgents = useMemo(() => {
    if (agents.length === 0) return [];
    const pinnedIds = user?.preferences.pinned_assistants ?? [];
    return pinnedIds
      .map((id) => agents.find((agent) => agent.id === id))
      .filter((agent): agent is MinimalAgent => !!agent);
  }, [agents, user?.preferences.pinned_assistants]);

  // The user state the local list was last copied under, set with the list
  // itself so the two never disagree. Until a copy, the list can be empty
  // although the user has pins.
  const [pinsCopiedFrom, setPinsCopiedFrom] = useState<UserResolution | null>(
    null
  );
  // Whose pins the list holds, so a user switch never writes another's list.
  const [pinsCopiedFor, setPinsCopiedFor] = useState<string | null>(null);
  // Writes still in flight. The shown list falls back to the saved pins only
  // once the last one settles, so a failure never hides a write that later
  // succeeds, and an earlier write's unsaved change never sticks.
  const pendingWritesRef = useRef(0);
  // The pins the server holds, as last copied or written.
  const savedPinsRef = useRef<MinimalAgent[]>([]);
  // Whose pins those are, so a write that settles after an account switch
  // never becomes the new account's baseline.
  const savedPinsForRef = useRef<string | null>(null);

  useEffect(() => {
    if (agents.length > 0) {
      setLocalPinnedAgents(serverPinnedAgents);
      setPinsCopiedFrom(userResolution);
      setPinsCopiedFor(user?.id ?? null);
      savedPinsRef.current = serverPinnedAgents;
      savedPinsForRef.current = user?.id ?? null;
    }
  }, [serverPinnedAgents, agents.length, userResolution, user?.id]);
  const hasSyncedPins = pinsCopiedFrom !== null && pinsCopiedFrom !== "loading";

  // Loading until the agents and the user's pins are both in the list.
  const isLoading =
    isLoadingAgents ||
    userResolution === "loading" ||
    (agents.length > 0 && !hasSyncedPins);
  // A write sends the whole list, so it needs the saved pins in it: copied
  // from a resolved user, not while /api/me is unavailable, and not in the
  // render where it recovers before the copy lands.
  const canWritePins =
    !isLoading &&
    userResolution === "resolved" &&
    pinsCopiedFrom === "resolved" &&
    user !== null &&
    pinsCopiedFor === user.id;

  // Sends a whole list and settles it: a success becomes the saved pins (for
  // the account that sent it); after the last write in flight, the shown list
  // is the saved pins.
  const writePins = useCallback(
    async (list: MinimalAgent[]) => {
      if (list.some((agent) => isFixtureId(agent.id))) return;
      setLocalPinnedAgents(list);
      pendingWritesRef.current += 1;
      const writer = savedPinsForRef.current;
      try {
        await pinAgents(list.map((a) => a.id));
        if (savedPinsForRef.current === writer) savedPinsRef.current = list;
        refreshUser();
        // A new pin also adds the agent.
        void mutate(SWR_KEYS.agentStates);
      } finally {
        pendingWritesRef.current -= 1;
        if (pendingWritesRef.current === 0)
          setLocalPinnedAgents(savedPinsRef.current);
      }
    },
    [refreshUser, mutate]
  );

  const togglePinnedAgent = useCallback(
    async (agent: MinimalAgent, shouldPin: boolean) => {
      // A write before the pins sync would send a partial list and drop pins.
      // Pins here are mostly automatic (opening a chat), so a refused one is
      // skipped quietly; the pin button is disabled meanwhile.
      if (!canWritePins || isFixtureId(agent.id)) return;
      // Shown before the server agrees; `writePins` puts back the saved pins
      // after a failure, or callers keep reading a pin that never happened.
      const newPinned = shouldPin
        ? [...localPinnedAgents, agent]
        : localPinnedAgents.filter((a) => a.id !== agent.id);
      await writePins(newPinned);
    },
    [canWritePins, localPinnedAgents, writePins]
  );

  const updatePinnedAgents = useCallback(
    async (newPinnedAgents: MinimalAgent[]) => {
      // A reorder is a user action, so its caller reports a refused write.
      if (!canWritePins) throw new Error("Pins are not loaded yet");
      await writePins(newPinnedAgents);
    },
    [canWritePins, writePins]
  );

  return {
    pinnedAgents: localPinnedAgents,
    togglePinnedAgent,
    updatePinnedAgents,
    isLoading,
    canWritePins,
  };
}

/**
 * Pins the agent behind a chat, unless it is pinned already.
 *
 * Opening a chat is how its agent earns a place in the sidebar, so every way of
 * opening one owes this — the sidebar's own rows and the folded projects
 * popover both. It lives here so the two cannot drift.
 *
 * Three chats pin nothing: one whose agent is gone or invisible to this user,
 * which is how a deleted or inaccessible agent degrades; one already pinned;
 * and a plain chat, because the sidebar filters the Assistant out of the
 * pinned list, so pinning it would write a row that is never drawn.
 *
 * A failed pin is reported and dropped. Opening the chat is what the user asked
 * for and has already happened by now, so the pin does not block anything — but
 * the sidebar will be missing an agent they expected, so they are told.
 */
export function usePinChatAgent() {
  const { agents } = useAgents();
  const { pinnedAgents, togglePinnedAgent } = usePinnedAgents();

  return useCallback(
    async (chatSession: ChatSession) => {
      const agent = agents.find((a) => a.id === chatSession.persona_id);
      if (!agent || agent.id === DEFAULT_AGENT_ID) return;
      if (pinnedAgents.some((a) => a.id === agent.id)) return;

      try {
        await togglePinnedAgent(agent, true);
      } catch {
        toast.error("Failed to pin the chat's agent");
      }
    },
    [agents, pinnedAgents, togglePinnedAgent]
  );
}

/**
 * The agent of the chat session: it answers each message that names no
 * agent (see {@link useAgentChip}). There is no agent-less chat — every
 * message is sent against one, and a plain chat is the Assistant, sent
 * explicitly as `personaId: 0`. So this answers whenever any agent is
 * available, and `undefined` means the list has not loaded or nothing is
 * eligible, not "no agent".
 *
 * Resolution, first match wins:
 *
 * 1. the open session's agent. The URL's agent (`?agentId=N`) is the chip's.
 * 2. the Assistant, when eligible — the plain-chat default
 * 3. the first pinned agent. A new user's pins are seeded from the featured
 *    agents at account creation, which is what "Set featured agents to help new
 *    users get started" means — by the time this runs they are ordinary pins.
 *    A user who has unpinned everything has nothing here and falls to step 4.
 * 4. anything eligible
 *
 * "Always Start with an Agent" (`disable_default_assistant`) is a constraint,
 * not a preference: with it on the Assistant is never a valid answer, so it
 * leaves the candidate set up front rather than being skipped at step 2. That
 * is what stops a session created before the setting was enabled from
 * routing back to it.
 *
 * An id that matches no eligible agent falls through, which is how a deleted,
 * inaccessible, or disabled agent degrades.
 *
 * This is a derivation, not state, so it re-resolves on navigation rather than
 * latching. Its inputs are shared — the open session, the SWR-backed
 * agent list — with one exception: {@link usePinnedAgents} keeps an optimistic
 * copy per hook instance, so during the moment after a pin toggle two callers
 * can disagree on step 3. Steps 1 and 2 answer in every ordinary case.
 */
export function useSessionAgent(): MinimalAgent | undefined {
  const { agents } = useAgents();
  const path = usePathname();
  const seeds = useSeeds();
  const examples = path === "/app" ? seeds.agents : undefined;
  const { pinnedAgents } = usePinnedAgents();
  const settings = useSettings();
  const { currentChatSession } = useChatSessions();

  const assistantDisabled = settings.disable_default_assistant ?? false;
  const sessionAgentId = currentChatSession?.persona_id;

  return useMemo(() => {
    // The constraint leaves the candidate set before anything is resolved, so
    // no later step can reach the Assistant by another route.
    const eligible = assistantDisabled
      ? agents.filter((agent) => agent.id !== DEFAULT_AGENT_ID)
      : agents;

    const named =
      eligible.find((agent) => agent.id === sessionAgentId) ??
      examples?.find((agent) => agent.id === sessionAgentId);
    if (named) return named;

    const assistant = eligible.find((agent) => agent.id === DEFAULT_AGENT_ID);
    if (assistant) return assistant;

    const pinned = pinnedAgents.find((pinnedAgent) =>
      eligible.some((agent) => agent.id === pinnedAgent.id)
    );
    return pinned ?? eligible[0];
  }, [agents, examples, assistantDisabled, pinnedAgents, sessionAgentId]);
}

const useAgentChipStore = create<{
  key: string | null;
  agentId: number | null;
}>(() => ({ key: null, agentId: null }));

/** The chip's current choice. A new choice is a new object. */
export function agentChipChoice(): object {
  return useAgentChipStore.getState();
}

/** Sets the chip of the chat that `key` names; a null agent removes it. */
export function setAgentChip(key: string | null, agentId: number | null) {
  useAgentChipStore.setState({ key, agentId });
}

/** Removes the choice of a new chat's chip (the chat that `key` names, or
 * any new chat), so the chip starts again from the URL's agent. A sent chat
 * keeps its choice. */
function resetNewChatChip(key?: string) {
  const stored = useAgentChipStore.getState();
  if (!stored.key?.startsWith("new:")) return;
  if (key !== undefined && stored.key !== key) return;
  setAgentChip(null, null);
}

/** A new chat's chip choice lasts while its page is open. The next visit to
 * the same URL, or New Session on it, starts from the URL's agent again, as
 * the first visit did. */
export function useNewChatChipLifetime(key: string | null) {
  useEffect(() => {
    if (!key?.startsWith("new:")) return;
    const unsubscribe = subscribeNewSessionNavigation(() =>
      resetNewChatChip(key)
    );
    return () => {
      unsubscribe();
      resetNewChatChip(key);
    };
  }, [key]);
}

/** The chat's chip: the agent that the user picked with `@`. It answers the
 * next messages in place of the session's, until the user stops it from the
 * chat title. A bookmark (`?agentId=N`) starts with N. `key` is null in a project and outside the chat pages (the
 * extension's new tab), which offer no agents. */
export function useAgentChip(): {
  key: string | null;
  agent: MinimalAgent | undefined;
  /** The user or a send set the chip in this chat. */
  chosen: boolean;
} {
  const appPosition = useAppPosition();
  const activeProject = useActiveProject();
  const { agents } = useAgents();
  const path = usePathname();
  const seeds = useSeeds();
  const sessionAgent = useSessionAgent();
  const incognito = useIncognitoOptional()?.incognitoEnabled ?? false;
  const stored = useAgentChipStore();
  // Only the app's chat pages offer agents. Any other path that reads as a
  // new session, such as the extension's new tab, keeps its own agent.
  const key =
    activeProject !== null || path !== "/app"
      ? null
      : (appPosition.chat() ??
        (appPosition.isNewSession() || appPosition.isAgent()
          ? `new:${appPosition.agent()}`
          : null));
  const agentId = stored.key === key ? stored.agentId : appPosition.agent();
  const agent = [
    ...agents,
    ...(path === "/app" ? (seeds.agents ?? []) : []),
  ].find((agent) => agent.id === agentId && agent.id !== DEFAULT_AGENT_ID);
  return {
    key,
    agent:
      key !== null && !incognito && agent?.id !== sessionAgent?.id
        ? agent
        : undefined,
    chosen: stored.key === key,
  };
}

/** The current agent: the chip's, else the session's. It answers the next
 * message. The new chat's greeting, the chat title, the starter prompts,
 * model, tools, `/` menu and the sidebar's highlight follow it. */
export function useActiveAgent(): MinimalAgent | undefined {
  const sessionAgent = useSessionAgent();
  return useAgentChip().agent ?? sessionAgent;
}

export function useAgentLabels() {
  const { mutate } = useSWRConfig();
  const { data: labels, error } = useSWR<AgentLabel[]>(
    SWR_KEYS.agentLabels,
    errorHandlingFetcher
  );

  const refreshLabels = async () => {
    return mutate(SWR_KEYS.agentLabels);
  };

  const createLabel = async (name: string): Promise<AgentLabel | null> => {
    const response = await fetch(SWR_KEYS.agentLabels, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });

    if (!response.ok) {
      return null;
    }

    const newLabel: AgentLabel = await response.json();
    mutate(
      SWR_KEYS.agentLabels,
      (currentLabels: AgentLabel[] | undefined) => [
        ...(currentLabels || []),
        newLabel,
      ],
      false
    );
    return newLabel;
  };

  const updateLabel = async (id: number, name: string) => {
    const response = await fetch(SWR_KEYS.adminAgentLabel(id), {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ label_name: name }),
    });

    if (response.ok) {
      mutate(
        SWR_KEYS.agentLabels,
        labels?.map((label) => (label.id === id ? { ...label, name } : label)),
        false
      );
    }

    return response;
  };

  const deleteLabel = async (id: number) => {
    const response = await fetch(SWR_KEYS.adminAgentLabel(id), {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
    });

    if (response.ok) {
      mutate(
        SWR_KEYS.agentLabels,
        labels?.filter((label) => label.id !== id),
        false
      );
    }

    return response;
  };

  return {
    labels,
    error,
    refreshLabels,
    createLabel,
    updateLabel,
    deleteLabel,
  };
}

const DEFAULT_ASSISTANT_TOOLS_URL = "/api/admin/default-assistant/tools";

type DefaultAssistantCache = ReturnType<typeof useSWRConfig>["cache"];

const defaultAssistantSaveTails = new WeakMap<
  DefaultAssistantCache,
  Promise<void>
>();

function enqueueDefaultAssistantSave(
  cache: DefaultAssistantCache,
  write: () => Promise<void>
): Promise<void> {
  const save = (defaultAssistantSaveTails.get(cache) ?? Promise.resolve()).then(
    write
  );
  const tail = save.catch(() => undefined);
  defaultAssistantSaveTails.set(cache, tail);
  void tail.then(() => {
    if (defaultAssistantSaveTails.get(cache) === tail)
      defaultAssistantSaveTails.delete(cache);
  });
  return save;
}

export function useDefaultAssistantConfiguration() {
  const { cache } = useSWRConfig();
  const { isGlobalHolder } = usePermissionAuthority(
    Permission.FULL_ADMIN_PANEL_ACCESS
  );
  const result = useSWR<DefaultAssistantConfiguration, Error>(
    isGlobalHolder ? SWR_KEYS.defaultAssistantConfig : null,
    errorHandlingFetcher
  );
  const [isSaving, setIsSaving] = useState(false);
  const pendingSaves = useRef(0);
  const isMounted = useRef(false);
  useEffect(() => {
    isMounted.current = true;
    return () => {
      isMounted.current = false;
    };
  }, []);
  const updateTools = async (toolIds: number[], enabled: boolean) => {
    const loaded = result.data;
    if (!isGlobalHolder || !loaded) return;
    pendingSaves.current += 1;
    setIsSaving(true);
    const affected = new Set(toolIds);
    const applySelection = (current: DefaultAssistantConfiguration) => {
      const remaining = current.tool_ids.filter((id) => !affected.has(id));
      return {
        ...current,
        tool_ids: enabled ? [...remaining, ...affected] : remaining,
      };
    };
    const save = enqueueDefaultAssistantSave(cache, async () => {
      await result.mutate(
        async (current) => {
          if (!current) return current;
          // Send only the change: a full list from this cache would overwrite
          // concurrent edits to the shared default assistant.
          const response = await fetch(DEFAULT_ASSISTANT_TOOLS_URL, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ tool_ids: toolIds, enabled }),
          });
          if (!response.ok)
            throw new Error(
              await parseErrorDetail(response, response.statusText)
            );
          const saved: DefaultAssistantConfiguration = await response.json();
          return saved;
        },
        {
          revalidate: false,
          optimisticData: (current) => applySelection(current ?? loaded),
          rollbackOnError: true,
        }
      );
    });
    try {
      await save;
    } finally {
      pendingSaves.current -= 1;
      if (isMounted.current) setIsSaving(pendingSaves.current > 0);
    }
  };
  return { ...result, isSaving, canEdit: isGlobalHolder, updateTools };
}

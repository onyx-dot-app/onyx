"use client";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useSeedRows, useSeeds } from "@/lib/dev/hooks";

import { usePathname } from "@opal/navigation";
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
import { bulkUpdateAgents, pinAgents } from "@/lib/agents/svc";
import type { AgentBulkSharing } from "@onyx-ai/shared/api";
import { useTranslations } from "next-intl";
import { can } from "@/lib/permissions/resource-actions";
import { useBulkSelection, type BulkSelection } from "@/hooks/useBulkSelection";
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
import { Permission, type User } from "@/lib/types";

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

function isAgentListKey(key: string): boolean {
  return (
    key.startsWith(SWR_KEYS.agents) ||
    key.startsWith(SWR_KEYS.adminPersona) ||
    key.startsWith(SWR_KEYS.adminAgents)
  );
}

/** Loads every agent list and agent page again, as after a change of an
 * agent's access. */
export function useRefreshAgentLists(): () => Promise<void> {
  const { mutate } = useSWRConfig();
  return useCallback(async () => {
    await mutate((key) => typeof key === "string" && isAgentListKey(key));
  }, [mutate]);
}

export interface AgentBulkSelection extends Omit<
  BulkSelection<Agent, AgentBulkSharing>,
  "failedAction"
> {
  failuresTitle: string;
}

/** Selection plus bulk share and delete requests for the admin table of
 * agents. `onDeleted` gets the ids of the deleted agents. */
export function useAgentBulkSelection({
  items,
  onDeleted,
}: {
  items: readonly Agent[];
  onDeleted?: (ids: ReadonlySet<string>) => void;
}): AgentBulkSelection {
  const t = useTranslations("admin.agents.bulk");
  const listCopy = useTranslations("customize.agents");
  const { mutate, cache } = useSWRConfig();
  const refreshLists = useRefreshAgentLists();
  const { failedAction, ...selection } = useBulkSelection<
    Agent,
    AgentBulkSharing
  >({
    items,
    adapter: {
      async send(action, targets, sharing) {
        const persona_ids = targets.map((agent) => agent.id);
        const result = await bulkUpdateAgents(
          action === "share"
            ? {
                action,
                persona_ids,
                sharing: sharing ?? { user_shares: [], group_shares: [] },
              }
            : { action, persona_ids }
        );
        return {
          succeeded: result.succeeded,
          failed: result.failed.map((failure) => ({
            id: failure.persona_id,
            detail: failure.detail,
          })),
        };
      },
      async dropDeleted(deleted) {
        onDeleted?.(deleted);
        await mutate<Agent[]>(
          (key) =>
            typeof key === "string" && key.startsWith(SWR_KEYS.adminPersona),
          (current) =>
            Array.isArray(current)
              ? current.filter((agent) => !deleted.has(String(agent.id)))
              : current,
          { revalidate: false }
        );
      },
      async refresh() {
        await refreshLists();
        return [...cache.keys()]
          .filter((key) => key.startsWith(SWR_KEYS.adminPersona))
          .every((key) => cache.get(key)?.error === undefined);
      },
      canShare: (agent) => can(agent, "share"),
      copy: {
        done: (action, count) =>
          t(action === "delete" ? "deleted" : "updated", { count }),
        failure: (action, count) =>
          t(action === "delete" ? "deleteFailure" : "partialFailure", {
            count,
          }),
        failed: t("failed"),
        refreshFailed: listCopy("loadFailed"),
      },
    },
  });
  return {
    ...selection,
    failuresTitle: t(
      failedAction === "delete" ? "deleteFailure" : "partialFailure",
      { count: selection.failures.length }
    ),
  };
}

/** The agents the user can add, by id, with whether each is on. A guest
 * has no states: the route needs a signed-in user, and a guest turns
 * nothing on. */
export function useAgentStates() {
  const { user, userResolution } = useUser();
  const guest = !!user?.is_anonymous_user;
  const { data, error, isLoading, mutate } = useSWR<AgentUserState[], Error>(
    guest || userResolution === "loading" ? null : SWR_KEYS.agentStates,
    errorHandlingFetcher,
    { revalidateOnFocus: false }
  );
  const states = useMemo(
    () => new Map((data ?? []).map((state) => [state.persona_id, state])),
    [data]
  );
  // The server has no state for a local example agent. It shows as one the
  // user can add; its actions are disabled.
  const stateOf = useCallback(
    (agentId: number): AgentUserState | undefined =>
      states.get(agentId) ??
      (isFixtureId(agentId)
        ? {
            persona_id: agentId,
            installation_policy: "AVAILABLE",
            active: false,
            can_toggle: true,
          }
        : undefined),
    [states]
  );
  return {
    states,
    stateOf,
    guest,
    error,
    isLoading: isLoading || userResolution === "loading",
    refresh: mutate,
  };
}

// One queue for the pin writes of every usePinnedAgents caller.
const usePinWriteQueue = create<{ queued: MinimalAgent[] | null }>(() => ({
  queued: null,
}));
let pinWriteChain: Promise<void> = Promise.resolve();
let pinWritesInFlight = 0;

/**
 * The agents pinned to the sidebar, and the writes that reorder or toggle them.
 *
 * A user with no pins has none. {@link useSessionAgent} falls back to the
 * agents that are on for the user.
 *
 * Writes show before the server confirms. Every caller shares one queue of
 * writes, so all of them show the same list.
 */
export function usePinnedAgents() {
  const { user, userResolution, refreshUser } = useUser();
  const { agents, isLoading: isLoadingAgents } = useAgents();
  const { mutate, cache } = useSWRConfig();

  const queuedPins = usePinWriteQueue((state) => state.queued);

  const serverPinnedAgents = useMemo(() => {
    if (agents.length === 0) return [];
    const pinnedIds = user?.preferences.pinned_assistants ?? [];
    return pinnedIds
      .map((id) => agents.find((agent) => agent.id === id))
      .filter((agent): agent is MinimalAgent => !!agent);
  }, [agents, user?.preferences.pinned_assistants]);

  // The user state the pins were last read under, so a write never sends a
  // partial list: not while /api/me loads or is unavailable, and never
  // another account's pins.
  const [pinsReadFrom, setPinsReadFrom] = useState<UserResolution | null>(null);
  const [pinsReadFor, setPinsReadFor] = useState<string | null>(null);
  useEffect(() => {
    if (agents.length > 0) {
      setPinsReadFrom(userResolution);
      setPinsReadFor(user?.id ?? null);
    }
  }, [serverPinnedAgents, agents.length, userResolution, user?.id]);
  const hasSyncedPins = pinsReadFrom !== null && pinsReadFrom !== "loading";

  // Loading until the agents and the user's pins are both in the list.
  const isLoading =
    isLoadingAgents ||
    userResolution === "loading" ||
    (agents.length > 0 && !hasSyncedPins);
  const canWritePins =
    !isLoading &&
    userResolution === "resolved" &&
    pinsReadFrom === "resolved" &&
    user !== null &&
    pinsReadFor === user.id;
  // The newest queued write, from any caller, else the saved pins.
  const pinnedAgents = queuedPins ?? serverPinnedAgents;

  // Each write sends the whole list, so writes from every caller (the
  // sidebar, Customize, auto-pin on send) run one at a time, in the order
  // they were made, and each builds on the newest queued list: an earlier
  // write that landed late, or a list copied before another write, would put
  // an older list back. The queue clears after the last write and the user
  // refresh, so the list never shows the old pins in between.
  const writePins = useCallback(
    async (list: MinimalAgent[]) => {
      if (list.some((agent) => isFixtureId(agent.id))) return;
      usePinWriteQueue.setState({ queued: list });
      pinWritesInFlight += 1;
      const write = pinWriteChain.then(() => pinAgents(list.map((a) => a.id)));
      pinWriteChain = write.then(
        () => undefined,
        () => undefined
      );
      try {
        // The server drops pins the user cannot make; cache what it kept, so
        // a failed refresh shows neither the old pins nor a rejected one.
        const ids = await write;
        // Writing data clears a failed read of the user, such as an ended
        // session, and that hides the session-ended dialog.
        if (cache.get(SWR_KEYS.me)?.error === undefined) {
          await mutate<User | null>(
            SWR_KEYS.me,
            (current) =>
              current && {
                ...current,
                preferences: { ...current.preferences, pinned_assistants: ids },
              },
            { revalidate: false }
          );
        }
        await refreshUser();
        // A new pin also adds the agent.
        void mutate(SWR_KEYS.agentStates);
      } finally {
        pinWritesInFlight -= 1;
        if (pinWritesInFlight === 0)
          usePinWriteQueue.setState({ queued: null });
      }
    },
    [refreshUser, mutate, cache]
  );

  const togglePinnedAgent = useCallback(
    async (agent: MinimalAgent, shouldPin: boolean) => {
      // A write before the pins sync would send a partial list and drop pins.
      // Pins here are mostly automatic (opening a chat), so a refused one is
      // skipped quietly; the pin button is disabled meanwhile.
      if (!canWritePins || isFixtureId(agent.id)) return;
      const current = usePinWriteQueue.getState().queued ?? serverPinnedAgents;
      if (shouldPin === current.some((a) => a.id === agent.id)) return;
      await writePins(
        shouldPin
          ? [...current, agent]
          : current.filter((a) => a.id !== agent.id)
      );
    },
    [canWritePins, serverPinnedAgents, writePins]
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
    pinnedAgents,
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
 * 3. the first pinned agent. A user who has unpinned everything has nothing
 *    here and falls to step 4.
 * 4. the first agent that is on for the user (Required, On by default, or
 *    added), so a new user with no pins gets an agent the organization chose
 * 5. anything eligible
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
  const {
    states,
    isLoading: statesLoading,
    error: statesError,
  } = useAgentStates();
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
    if (pinned) return pinned;

    // Until the states load, the agent that is on is not known; the
    // composer holds a send meanwhile, so a chat never starts with one that
    // is off. A failed load falls back to the first readable agent.
    if (statesLoading && !statesError) return undefined;
    const active = eligible.find((agent) => states.get(agent.id)?.active);
    return active ?? eligible[0];
  }, [
    agents,
    examples,
    assistantDisabled,
    pinnedAgents,
    states,
    statesLoading,
    statesError,
    sessionAgentId,
  ]);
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
export function resetNewChatChip(key?: string) {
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

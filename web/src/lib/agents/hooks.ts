"use client";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useSeedRows, useSeeds } from "@/lib/dev/hooks";

import { usePathname, useSearchParams } from "@opal/navigation";
import useSWR, { useSWRConfig } from "swr";
import { useState, useEffect, useMemo, useCallback, useRef } from "react";
import { create } from "zustand";
import { isAgentListKey, SWR_KEYS } from "@/lib/swr-keys";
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
import {
  errorHandlingFetcher,
  parseErrorDetail,
  type FetchError,
} from "@/lib/fetcher";
import { buildApiPath } from "@/lib/urlBuilder";
import { pinAgents } from "@/lib/agents/svc";
import type { ChatSession } from "@/app/app/types";
import { useUser } from "@/providers/UserProvider";
import type { UserResolution } from "@/providers/UserProvider";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { DEFAULT_AGENT_ID } from "@/lib/constants";
import { useSettings } from "@/lib/settings/hooks";
import { useProjectsContext } from "@/lib/projects/providers";
import useChatSessions from "@/hooks/useChatSessions";

import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission, type User } from "@/lib/types";

/**
 * Fetches the full list of agents visible to the current user.
 * Results are deduplicated for 60 s and not revalidated on focus to avoid
 * redundant round-trips across the app.
 */
export function useAgents({ includeExamples = false } = {}) {
  const { data, error, isLoading, mutate } = useSWR<MinimalAgent[], Error>(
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
    Agent[] | PaginatedAgentsResponse,
    FetchError
  >(url, errorHandlingFetcher);

  const agents =
    data === undefined ? [] : Array.isArray(data) ? data : data.items;

  const totalItems =
    data !== undefined && !Array.isArray(data)
      ? data.total_items
      : agents.length;

  return { agents, totalItems, error, isLoading, refresh: mutate };
}

/** Loads every agent list and agent page again, as after a change of an
 * agent's access. */
export function useRefreshAgentLists(): () => Promise<void> {
  const { mutate } = useSWRConfig();
  return useCallback(async () => {
    await mutate((key) => typeof key === "string" && isAgentListKey(key));
  }, [mutate]);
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
// The account of the newest pin read. A write queued under another account,
// before a sign-out and a sign-in, does not run: the cookies would be the
// new account's.
let pinWriterId: string | null = null;

/** The pinned agent IDs: the newest queued pin write, from any caller, else
 * the saved pins. Every view of the pins reads them here. */
export function usePinnedAgentIds(): number[] {
  const { user } = useUser();
  const queued = usePinWriteQueue((state) => state.queued);
  const saved = user?.preferences?.pinned_assistants;
  return useMemo(
    () => queued?.map((agent) => agent.id) ?? saved ?? [],
    [queued, saved]
  );
}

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
  useEffect(() => {
    const userId = user?.id ?? null;
    if (userId === pinWriterId) return;
    pinWriterId = userId;
    // Another account's queued list is not this account's pins.
    usePinWriteQueue.setState({ queued: null });
  }, [user?.id]);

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
  const pinnedIds = usePinnedAgentIds();
  const pinnedAgents = useMemo(
    () =>
      pinnedIds
        .map(
          (id) =>
            queuedPins?.find((agent) => agent.id === id) ??
            agents.find((agent) => agent.id === id)
        )
        .filter((agent): agent is MinimalAgent => !!agent),
    [pinnedIds, queuedPins, agents]
  );

  // Each write sends the whole list, so writes from every caller (the
  // sidebar, Customize, the agent page) run one at a time, in the order
  // they were made, and each builds on the newest queued list: an earlier
  // write that landed late, or a list copied before another write, would put
  // an older list back. The queue clears after the last write and the user
  // refresh, so the list never shows the old pins in between.
  const writePins = useCallback(
    async (list: MinimalAgent[]) => {
      if (list.some((agent) => isFixtureId(agent.id))) return;
      usePinWriteQueue.setState({ queued: list });
      pinWritesInFlight += 1;
      const writer = user?.id ?? null;
      const write = pinWriteChain.then(() =>
        pinWriterId === writer ? pinAgents(list.map((a) => a.id)) : null
      );
      pinWriteChain = write.then(
        () => undefined,
        () => undefined
      );
      try {
        // The server drops pins the user cannot make; cache what it kept, so
        // a failed refresh shows neither the old pins nor a rejected one.
        const ids = await write;
        // The account changed while the write ran: its pins are not the
        // cached user's.
        if (ids === null || pinWriterId !== writer) return;
        // Writing data clears a failed read of the user, such as an ended
        // session, and that hides the session-ended dialog.
        if (cache.get(SWR_KEYS.me)?.error === undefined) {
          await mutate<User | null>(
            SWR_KEYS.me,
            (current) =>
              current && current.id === writer
                ? {
                    ...current,
                    preferences: {
                      ...current.preferences,
                      pinned_assistants: ids,
                    },
                  }
                : current,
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
    [refreshUser, mutate, cache, user?.id]
  );

  const togglePinnedAgent = useCallback(
    async (agent: MinimalAgent, shouldPin: boolean) => {
      // A write before the pins sync would send a partial list and drop pins.
      // The pin buttons are disabled meanwhile, so a refused one is skipped
      // quietly.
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

  // Disable unpins the agent on the server. The cached user drops the pin
  // too, so a failed refresh of the user does not leave it showing.
  const dropCachedPin = useCallback(
    async (agentId: number) => {
      if (cache.get(SWR_KEYS.me)?.error !== undefined) return;
      await mutate<User | null>(
        SWR_KEYS.me,
        (current) =>
          current && {
            ...current,
            preferences: {
              ...current.preferences,
              pinned_assistants: (
                current.preferences.pinned_assistants ?? []
              ).filter((id) => id !== agentId),
            },
          },
        { revalidate: false }
      );
    },
    [mutate, cache]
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
    dropCachedPin,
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
 * The agent this chat is running on. There is no agent-less chat — every
 * message is sent against one, and a plain chat is the Assistant, sent
 * explicitly as `personaId: 0`. So this answers whenever any agent is
 * available, and `undefined` means the list has not loaded or nothing is
 * eligible, not "no agent".
 *
 * Resolution, first match wins:
 *
 * 1. the agent the location names — the open session's, or the URL's. These
 *    are disjoint in practice: `AGENT_ID` is stripped from the URL the moment
 *    a chat opens (`PARAMS_TO_SKIP` in `app/app/services/lib.tsx`). The session
 *    wins anyway, for a hand-written URL carrying both — the messages already
 *    on screen came from the session's agent, and the URL's would mislabel
 *    them.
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
 * is what stops a stale `?agentId=0`, or a session created before the setting
 * was enabled, from routing back to it.
 *
 * An id that matches no eligible agent falls through, which is how a deleted,
 * inaccessible, or disabled agent degrades.
 *
 * This is a derivation, not state, so it re-resolves on navigation rather than
 * latching. Its inputs are shared: the open session, the SWR-backed agent
 * list and the pin queue of {@link usePinnedAgents}.
 */
export function useActiveAgent(): MinimalAgent | undefined {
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
  const searchParams = useSearchParams();
  const { currentChatSession } = useChatSessions();

  const assistantDisabled = settings.disable_default_assistant ?? false;
  const urlAgentIdRaw = searchParams?.get(SEARCH_PARAM_NAMES.AGENT_ID);
  const sessionAgentId = currentChatSession?.persona_id;

  return useMemo(() => {
    // The constraint leaves the candidate set before anything is resolved, so
    // no later step can reach the Assistant by another route.
    const eligible = assistantDisabled
      ? agents.filter((agent) => agent.id !== DEFAULT_AGENT_ID)
      : agents;

    const namedId =
      sessionAgentId ?? (urlAgentIdRaw ? parseInt(urlAgentIdRaw) : undefined);
    const named =
      eligible.find((agent) => agent.id === namedId) ??
      examples?.find((agent) => agent.id === namedId);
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
    urlAgentIdRaw,
  ]);
}

// The key of a new chat's chip starts with this; the URL's agent follows.
const NEW_CHAT_CHIP_KEY = "new:";

/**
 * The files attached to the agent in the editor. An upload can end before the
 * form renders again, so the latest IDs are kept here and not read from the
 * last render. Call `syncFileIds` with the form's IDs on each render, and make
 * each change through `changeFileIds`.
 */
export function useAgentFileIds() {
  const { beginUpload } = useProjectsContext();
  const fileIdsRef = useRef<string[]>([]);

  function syncFileIds(ids: string[]) {
    fileIdsRef.current = ids;
  }

  function changeFileIds(
    change: (ids: string[]) => string[],
    setFileIds: (ids: string[]) => void
  ) {
    fileIdsRef.current = change(fileIdsRef.current);
    setFileIds(fileIdsRef.current);
  }

  async function uploadFiles(
    files: File[],
    setFileIds: (ids: string[]) => void
  ) {
    if (files.length === 0) return;
    try {
      const optimistic = await beginUpload(
        files,
        null,
        (result) => {
          const finalIds = new Map(
            result.user_files.map((file) => [file.temp_id, file.id])
          );
          changeFileIds(
            (ids) => ids.map((id) => finalIds.get(id) ?? id),
            setFileIds
          );
        },
        (failedTempIds) => {
          // A rejected file must not stay as "uploading", which disables Save.
          const failed = new Set(failedTempIds);
          changeFileIds(
            (ids) => ids.filter((id) => !failed.has(id)),
            setFileIds
          );
        }
      );
      changeFileIds(
        (ids) => [...ids, ...optimistic.map((file) => file.id)],
        setFileIds
      );
    } catch (error) {
      console.error("Upload error:", error);
    }
  }

  return { syncFileIds, changeFileIds, uploadFiles };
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

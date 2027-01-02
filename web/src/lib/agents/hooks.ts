"use client";
import type { UserPlaceholderValues } from "@onyx-ai/shared/api";
import type { PlaceholderValues } from "@/lib/agents/promptPlaceholders";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useSeedRows, useSeeds } from "@/lib/dev/hooks";

import { useKeptPageShown, usePathname } from "@opal/navigation";
import { useTranslations } from "next-intl";
import { useIncognitoOptional } from "@/providers/IncognitoProvider";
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
import { bulkUpdateAgents, pinAgents } from "@/lib/agents/svc";
import type { AgentBulkSharing } from "@onyx-ai/shared/api";
import { can } from "@/lib/permissions/resource-actions";
import { useBulkSelection, type BulkSelection } from "@/hooks/useBulkSelection";
import { useUser } from "@/providers/UserProvider";
import type { UserResolution } from "@/providers/UserProvider";
import {
  subscribeNewSessionNavigation,
  useAppPosition,
} from "@/lib/navigation/hooks";
import { useActiveProject } from "@/lib/projects/hooks";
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

/** Selection plus bulk share and delete requests for the admin table of
 * agents. */
export function useAgentBulkSelection(
  items: readonly Agent[]
): BulkSelection<Agent, AgentBulkSharing> {
  const t = useTranslations("admin.agents.bulk");
  const listCopy = useTranslations("customize.agents");
  const { mutate, cache } = useSWRConfig();
  const refreshLists = useRefreshAgentLists();
  return useBulkSelection<Agent, AgentBulkSharing>({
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
        // An agent's page caches its detail and does not load it again on
        // its next visit, so a changed or deleted agent's detail goes.
        await Promise.all(
          result.succeeded.map((id) =>
            mutate(SWR_KEYS.agent(id), undefined, { revalidate: true })
          )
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
 * The agent of the chat session: it answers each message of the chat. A new
 * chat's chip ({@link useAgentChip}) starts the chat with another agent.
 * There is no agent-less chat — every message is sent against one, and a
 * plain chat is the Assistant, sent explicitly as `personaId: 0`. So this answers whenever any agent is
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
 * latching. Its inputs are shared: the open session, the SWR-backed agent
 * list and the pin queue of {@link usePinnedAgents}.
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

// The key of a new chat's chip starts with this; the URL's agent follows.
const NEW_CHAT_CHIP_KEY = "new:";

// The new chat (`key`) whose chosen agent the user stopped.
const useAgentChipStore = create<{ key: string | null }>(() => ({ key: null }));

/** Stops the chip of the new chat that `key` names (the greeting's stop
 * control and Backspace), so the session's agent answers; null forgets any
 * stop. */
export function stopAgentChip(key: string | null) {
  useAgentChipStore.setState({ key });
}

/** Forgets the stop of a new chat's chip (the chat that `key` names, or any
 * new chat), so the chip starts again from the URL's agent. */
export function resetNewChatChip(key?: string) {
  const stored = useAgentChipStore.getState();
  if (!stored.key?.startsWith(NEW_CHAT_CHIP_KEY)) return;
  if (key !== undefined && stored.key !== key) return;
  stopAgentChip(null);
}

/** A new chat's chip stop lasts while its page is open and shows. The next
 * visit to the same URL, or New Session on it, starts from the URL's agent
 * again, as the first visit did. A kept page stays mounted while another
 * page shows, so hiding it ends the stop too. */
export function useNewChatChipLifetime(key: string | null) {
  const shown = useKeptPageShown();
  useEffect(() => {
    if (key?.startsWith(NEW_CHAT_CHIP_KEY) && !shown) resetNewChatChip(key);
  }, [key, shown]);
  useEffect(() => {
    if (!key?.startsWith(NEW_CHAT_CHIP_KEY)) return;
    const unsubscribe = subscribeNewSessionNavigation(() =>
      resetNewChatChip(key)
    );
    return () => {
      unsubscribe();
      resetNewChatChip(key);
    };
  }, [key]);
}

/** A new chat's chip: the agent that the user chose to start the chat with
 * (`?agentId=N`, from a pinned row, the agent page or card, a starter or a
 * bookmark). The greeting's stop control and Backspace remove it
 * (`stopAgentChip`). `key` is null in an existing chat, in a project
 * and outside the chat pages (the extension's new tab). */
export function useAgentChip(): {
  key: string | null;
  agent: MinimalAgent | undefined;
  /** The URL names an agent that the user cannot read, so the session's
   * agent answers in its place. */
  unavailable: boolean;
} {
  const appPosition = useAppPosition();
  const activeProject = useActiveProject();
  const { agents, isLoading: agentsLoading, error: agentsError } = useAgents();
  const path = usePathname();
  const seeds = useSeeds();
  const sessionAgent = useSessionAgent();
  const incognito = useIncognitoOptional()?.incognitoEnabled ?? false;
  const stored = useAgentChipStore();
  // Only the app's new chat pages offer a chip. Any other path that reads as
  // a new session, such as the extension's new tab, keeps its own agent.
  const key =
    activeProject !== null ||
    path !== "/app" ||
    appPosition.chat() !== null ||
    !(appPosition.isNewSession() || appPosition.isAgent())
      ? null
      : `${NEW_CHAT_CHIP_KEY}${appPosition.agent()}`;
  const agentId = stored.key === key ? null : appPosition.agent();
  const agent = [
    ...agents,
    ...(path === "/app" ? (seeds.agents ?? []) : []),
  ].find((agent) => agent.id === agentId && agent.id !== DEFAULT_AGENT_ID);
  const urlAgentId = appPosition.agent();
  return {
    key,
    agent:
      key !== null && !incognito && agent?.id !== sessionAgent?.id
        ? agent
        : undefined,
    unavailable:
      key !== null &&
      stored.key !== key &&
      urlAgentId !== null &&
      urlAgentId !== DEFAULT_AGENT_ID &&
      !agentsLoading &&
      !agentsError &&
      agent === undefined,
  };
}

/** A link to an agent that the user cannot read (`chip.unavailable`) says
 * so once per chat, with the agent page's words, which do not tell whether
 * the agent exists. The session's agent answers. */
export function useAgentLinkNotice(chip: {
  key: string | null;
  unavailable: boolean;
}) {
  const detailCopy = useTranslations("customize.detail");
  const warned = useRef<string | null>(null);
  useEffect(() => {
    if (!chip.unavailable || chip.key === null) return;
    if (warned.current === chip.key) return;
    warned.current = chip.key;
    toast.error(detailCopy("notFoundMessage", { kind: "agent" }));
  }, [chip.unavailable, chip.key, detailCopy]);
}

/** The sidebar's one highlighted row outside a chat. A new chat, from New
 * Session or from an agent's link, highlights its agent's row when the agent
 * is pinned, else New Session. A chat highlights its own row, in Pinned or in
 * Recents, instead, and a shared chat highlights its row in Shared, no agent
 * row. */
export function useSidebarHighlight(): {
  pinnedAgentId: number | null;
  newSession: boolean;
} {
  const activeAgent = useActiveAgent();
  const appPosition = useAppPosition();
  const pinnedIds = usePinnedAgentIds();
  const newChat = appPosition.isAgent() || appPosition.isNewSession();
  const pinnedAgentId =
    newChat &&
    activeAgent &&
    activeAgent.id !== DEFAULT_AGENT_ID &&
    pinnedIds.includes(activeAgent.id)
      ? activeAgent.id
      : null;
  return { pinnedAgentId, newSession: newChat && pinnedAgentId === null };
}

/** The current agent: a new chat's chip, else the session's. It answers the
 * next message. The new chat's greeting, the chat title, the starter prompts,
 * model, tools, `/` menu and the sidebar's highlight follow it. */
export function useActiveAgent(): MinimalAgent | undefined {
  const sessionAgent = useSessionAgent();
  return useAgentChip().agent ?? sessionAgent;
}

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

/** The caller's `{{user.<key>}}` values. Fetched only while `enabled`. */
export function usePlaceholderValues(enabled: boolean): PlaceholderValues {
  const { data } = useSWR<UserPlaceholderValues>(
    enabled ? SWR_KEYS.userPlaceholderValues : null,
    errorHandlingFetcher,
    { revalidateOnFocus: false }
  );
  return data?.values;
}

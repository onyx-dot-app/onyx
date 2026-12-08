"use client";

import { useCallback, useMemo } from "react";
import useSWR, { useSWRConfig } from "swr";
import { useTranslations } from "next-intl";
import type { SelectOption } from "@opal/components";
import { errorHandlingFetcher, skipRetryOnAuthError } from "@/lib/fetcher";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { refreshSkillLists } from "@/lib/skills/cache";
import { usePolicyOptions } from "@/lib/skills/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useAvailableTools } from "@/lib/tools/hooks";
import { Permission } from "@/lib/types";
import type {
  RequestedServer,
  AdminIntegration,
  AdminIntegrationDetail,
  AgentCatalogIntegration,
  IntegrationActionsResponse,
  IntegrationPreset,
  MemberActionPolicies,
  MemberIntegration,
} from "@/lib/integrations/types";

export function useAdminIntegrations(enabled = true) {
  return useSWR<AdminIntegration[], Error>(
    enabled ? SWR_KEYS.adminIntegrations : null,
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

export function useRequestedIntegrations(enabled: boolean) {
  return useSWR<RequestedServer[], Error>(
    enabled ? SWR_KEYS.adminRequestedIntegrations : null,
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

/** Refreshes every list that adding or uninstalling an integration changes,
 * including the servers that plugins request and the playground's caps. With
 * `withSkills`, also the skill lists, whose needs a linked server URL can
 * meet. */
export function useRefreshIntegrationLists(
  withSkills = false
): () => Promise<void> {
  const { mutate } = useSWRConfig();
  return useCallback(async () => {
    await Promise.all([
      mutate(SWR_KEYS.adminIntegrations),
      mutate(SWR_KEYS.adminRequestedIntegrations),
      mutate(SWR_KEYS.integrations),
      mutate(SWR_KEYS.playgroundCaps),
      withSkills && refreshSkillLists(mutate),
    ]);
  }, [mutate, withSkills]);
}

/** The integrations that the user can attach to an agent. */
export function useAgentIntegrationCatalog() {
  return useSWR<AgentCatalogIntegration[], Error>(
    SWR_KEYS.agentIntegrationCatalog,
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

export function useAdminIntegration(id: number) {
  return useSWR<AdminIntegrationDetail, Error>(
    SWR_KEYS.adminIntegration(id),
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

export function useAdminIntegrationActions(id: number) {
  return useSWR<IntegrationActionsResponse, Error>(
    SWR_KEYS.adminIntegrationActions(id),
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

export function useMemberIntegrations() {
  return useSWR<MemberIntegration[], Error>(
    SWR_KEYS.integrations,
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

/** A tool call's integration: the one the call names, else the tool list's.
 *  A tool's qualified name is no source: saved chats hold names whose ID is
 *  of a tool or a server. `integration` is null until the list loads. */
export function useToolIntegration(
  toolId: number | null | undefined,
  callIntegrationId: number | null | undefined
): { integrationId: number | null; integration: MemberIntegration | null } {
  const { tools } = useAvailableTools();
  const { data: integrations } = useMemberIntegrations();
  const integrationId =
    callIntegrationId ??
    tools.find((tool) => tool.id === toolId)?.integration_id ??
    null;
  const integration =
    integrationId === null
      ? null
      : (integrations?.find((item) => item.id === integrationId) ?? null);
  return { integrationId, integration };
}

/** The user's "Don't ask me" choices. Pass `null` to skip the request. */
export function useMemberActionPolicies(id: number | null) {
  return useSWR<MemberActionPolicies, Error>(
    id === null ? null : SWR_KEYS.integrationActionPolicies(id),
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

export function useIntegrationPresets(enabled: boolean) {
  return useSWR<IntegrationPreset[], Error>(
    enabled ? SWR_KEYS.adminIntegrationPresets : null,
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

export interface AgentChatIntegrations {
  /** Every integration of the agent, null until it loads. Tool options name
   * these. */
  integrationIds: number[] | null;
  /** The agent's integrations that the user can read, sorted by name. */
  integrations: MemberIntegration[];
  isLoading: boolean;
  error: Error | undefined;
  /** Reads the integration statuses and the agent's integrations again. */
  refresh: () => Promise<void>;
}

/**
 * The integrations a chat of the agent uses for the user, as the server
 * decides them. Null until it loads and on a failed read: an empty list would
 * read as a complete catalog, and the composer would leave every integration
 * out of a send.
 */
export function useAgentIntegrationIds(agentId: number | undefined) {
  const { data, error, isLoading, mutate } = useSWR<number[], Error>(
    agentId === undefined ? null : SWR_KEYS.agentIntegrationIds(agentId),
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
  // SWR keeps the last data after a failed read, so an error means unknown.
  const integrationIds = useMemo(
    () =>
      data === undefined || error !== undefined
        ? null
        : [...new Set(data)].sort((a, b) => a - b),
    [data, error]
  );
  return { integrationIds, error, isLoading, mutate };
}

/** The integrations of an agent that a chat uses for the user. */
export function useAgentChatIntegrations(
  agentId: number | undefined
): AgentChatIntegrations {
  const members = useMemberIntegrations();
  const ids = useAgentIntegrationIds(agentId);
  const data = members.data;
  const { integrationIds } = ids;

  const integrations = useMemo(() => {
    const wanted = new Set(integrationIds ?? []);
    return (data ?? [])
      .filter((integration) => wanted.has(integration.id))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [data, integrationIds]);

  const { mutate: refreshIntegrations } = members;
  const { mutate: refreshIds } = ids;
  const refresh = useCallback(async () => {
    await Promise.all([refreshIntegrations(), refreshIds()]);
  }, [refreshIntegrations, refreshIds]);

  return {
    integrationIds,
    integrations,
    isLoading: members.isLoading || ids.isLoading,
    error: members.error ?? ids.error,
    refresh,
  };
}

interface AgentPreference {
  disabled_integration_ids?: number[] | null;
}

type AgentPreferences = Record<string, AgentPreference>;

interface PendingWrite {
  body: AgentPreference | null;
}

// The PATCH replaces the agent's record, so writes run one at a time.
let preferenceWrites: Promise<unknown> = Promise.resolve();

/** The integrations the user turned off for each agent
 * (`disabled_integration_ids`). */
export function useAgentIntegrationPreferences(enabled: boolean) {
  const { data, error, mutate } = useSWR<AgentPreferences | null, Error>(
    enabled ? SWR_KEYS.assistantPreferences : null,
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError, revalidateOnFocus: false }
  );
  // A failed read is not loaded: an empty list would show each integration on,
  // and a switch could not save.
  const loaded = !enabled || data !== undefined;

  const disabledIntegrationIds = useCallback(
    (agentId: number): number[] | null =>
      loaded ? (data?.[String(agentId)]?.disabled_integration_ids ?? []) : null,
    [data, loaded]
  );
  const retry = useCallback(() => mutate(), [mutate]);

  const setIntegrationsDisabled = useCallback(
    async (
      agentId: number,
      integrationIds: readonly number[],
      disabled: boolean
    ): Promise<void> => {
      const key = String(agentId);
      // The whole read, change, write and recovery runs in the queue, so a
      // failed write is read back before the next body is built.
      const run = async (): Promise<void> => {
        const pending: PendingWrite = { body: null };
        await mutate(
          (current) => {
            // Not loaded: a write would drop the saved choices.
            if (current === undefined) return current;
            const record = current?.[key];
            const saved = record?.disabled_integration_ids ?? [];
            const next = disabled
              ? [...new Set([...saved, ...integrationIds])]
              : saved.filter((id) => !integrationIds.includes(id));
            pending.body = { disabled_integration_ids: next };
            return {
              ...current,
              [key]: { ...record, disabled_integration_ids: next },
            };
          },
          { revalidate: false }
        );
        const sent = pending.body;
        if (sent === null)
          throw new Error("The integration preferences have not loaded.");
        try {
          const response = await fetch(
            `/api/user/assistant/${agentId}/preferences`,
            {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(sent),
            }
          );
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
        } catch (writeError) {
          // A refused or lost write: read the saved list back.
          await mutate();
          throw writeError;
        }
      };
      const write = preferenceWrites.then(run);
      preferenceWrites = write.catch(() => undefined);
      await write;
    },
    [mutate]
  );

  return {
    loaded,
    error,
    retry,
    disabledIntegrationIds,
    setIntegrationsDisabled,
  };
}

type AvailabilitySubject = Pick<
  AdminIntegration,
  "enabled" | "installation_policy" | "needs_setup"
>;

/** The availability choices of an integration: Off, then the install
 * settings. Only an organization-wide action manager changes the install
 * setting, and not before the setup is finished; Off and the saved setting
 * stay open to each manager. */
export function useIntegrationAvailabilityOptions(
  integration: AvailabilitySubject | undefined
): SelectOption[] {
  const t = useTranslations("admin.integrations");
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const lockReason = integration?.needs_setup
    ? t("installation.needsSetup")
    : isGlobalHolder
      ? null
      : t("installation.globalOnly");
  return [
    {
      value: "OFF",
      title: t("status.off"),
      description: t("installation.off"),
    },
    ...usePolicyOptions().map((option) => ({
      ...option,
      description:
        option.value === "NOT_AVAILABLE"
          ? t("installation.notAvailable")
          : option.value === "REQUIRED"
            ? t("installation.required")
            : option.description,
      ...(lockReason !== null &&
        option.value !== integration?.installation_policy && {
          disabled: true,
          tooltip: lockReason,
        }),
    })),
  ];
}

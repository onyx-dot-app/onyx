"use client";

import { useCallback, useMemo } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { toast } from "@opal/layouts";
import {
  errorHandlingFetcher,
  skipRetryOnAuthError,
  skipRetryOnRefusedSignIn,
} from "@/lib/fetcher";
import { refreshSkillLists } from "@/lib/skills/cache";
import {
  promptInsert,
  resourceFiles,
  splitAttachable,
} from "@/lib/integrations/mcpContext";
import {
  completeMcpArgument,
  getMcpPrompt,
  readMcpResource,
} from "@/lib/integrations/svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useAvailableTools } from "@/lib/tools/hooks";
import type {
  RequestedServer,
  AdminIntegration,
  AdminIntegrationDetail,
  AgentCatalogIntegration,
  IntegrationActionsResponse,
  IntegrationPreset,
  McpCompletion,
  McpCompletionRequest,
  McpContext,
  McpPrompt,
  McpResourceReadRequest,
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

/** Pass `null` to skip the request. */
export function useAdminIntegrationActions(id: number | null) {
  return useSWR<IntegrationActionsResponse, Error>(
    id === null ? null : SWR_KEYS.adminIntegrationActions(id),
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

export function useMemberIntegrations(enabled = true) {
  return useSWR<MemberIntegration[], Error>(
    enabled ? SWR_KEYS.integrations : null,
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
  // Revalidates on focus: turning an integration on in another tab changes
  // which ids the default agent uses.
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

/** The integrations of an agent that a chat uses for the user. Nothing is
 * fetched until ``enabled``. */
export function useAgentChatIntegrations(
  agentId: number | undefined,
  enabled = true
): AgentChatIntegrations {
  const members = useMemberIntegrations(enabled);
  const ids = useAgentIntegrationIds(enabled ? agentId : undefined);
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

/** What an MCP server offers, for its integration page: read with the
 * credential that a manager's action refresh uses, or that the member's chat
 * uses. `version` names the server and connection that the page shows, so a
 * change of either reads the server again. Pass `null` to skip the request. */
export function useMcpCapabilities(
  integrationId: number | null,
  scope: "admin" | "member",
  version: string
) {
  return useSWR<McpContext, Error, [string, string] | null>(
    integrationId === null
      ? null
      : [
          scope === "admin"
            ? SWR_KEYS.adminIntegrationMcpCapabilities(integrationId)
            : SWR_KEYS.integrationMcpCapabilities(integrationId),
          version,
        ],
    ([url]) => errorHandlingFetcher<McpContext>(url),
    { onErrorRetry: skipRetryOnRefusedSignIn, revalidateOnFocus: false }
  );
}

/** Reads the capabilities of an integration again, for every version. */
export function useRefreshMcpCapabilities() {
  const { mutate } = useSWRConfig();
  return (integrationId: number) =>
    mutate(
      (key) =>
        Array.isArray(key) &&
        (key[0] === SWR_KEYS.integrationMcpCapabilities(integrationId) ||
          key[0] === SWR_KEYS.adminIntegrationMcpCapabilities(integrationId))
    );
}

/** The resources, templates and prompts of an MCP server, read with the
 * user's credentials. Pass `null` to skip the request. */
export function useMcpContext(
  integrationId: number | null,
  agentId: number | undefined
) {
  return useSWR<McpContext, Error>(
    integrationId === null || agentId === undefined
      ? null
      : SWR_KEYS.integrationMcpContext(integrationId, agentId),
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError, revalidateOnFocus: false }
  );
}

/** The server's suggestions for one argument. Pass `null` to skip. */
export function useMcpCompletion(
  integrationId: number,
  request: McpCompletionRequest | null
) {
  return useSWR<McpCompletion, Error>(
    request === null
      ? null
      : SWR_KEYS.integrationMcpCompletion(
          integrationId,
          JSON.stringify(request)
        ),
    () =>
      request === null
        ? { values: [], has_more: false }
        : completeMcpArgument(integrationId, request),
    // A suggestion that fails is left out; typed values still work.
    {
      revalidateOnFocus: false,
      keepPreviousData: true,
      shouldRetryOnError: false,
    }
  );
}

export interface McpContextActionsProps {
  agentId: number | undefined;
  /** Whether the attach menu is open: the server list loads only then. */
  enabled: boolean;
  /** Attach files to the message, as an upload does. */
  onAttachFiles: (files: File[]) => void;
  /** Put a prompt's text in the composer. */
  onInsertPrompt: (text: string) => void;
  /** The chat the composer writes to now. A result that arrives after the
   * user moved to another chat is dropped. */
  currentScope: () => string;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** The connected MCP servers of the agent, and the reads that add their
 * resources and prompts to the composer. */
export function useMcpContextActions({
  agentId,
  enabled,
  onAttachFiles,
  onInsertPrompt,
  currentScope,
}: McpContextActionsProps) {
  const t = useTranslations("chat.input.mcpContext");
  const { integrations } = useAgentChatIntegrations(agentId, enabled);
  const servers = integrations.filter(
    (integration) =>
      integration.kind === "mcp" && integration.status.state === "connected"
  );

  function attach(files: File[]): void {
    const { attachable, untyped } = splitAttachable(files);
    if (untyped.length > 0)
      toast.error(t("toasts.untypedFile", { names: untyped.join(", ") }));
    if (attachable.length > 0) onAttachFiles(attachable);
  }

  async function attachResource(
    integrationId: number,
    request: McpResourceReadRequest
  ): Promise<void> {
    const scope = currentScope();
    try {
      const files = resourceFiles(
        await readMcpResource(integrationId, request)
      );
      if (files.length === 0) {
        toast.error(t("toasts.emptyResource"));
      } else if (currentScope() !== scope) {
        toast.error(t("toasts.chatChanged"));
      } else {
        attach(files);
      }
    } catch (error) {
      toast.error(t("toasts.readFailed", { error: errorText(error) }));
    }
  }

  /** Reads the prompt and its linked resources, then adds them together,
   * so a send never goes out with only part of the prompt. */
  async function runPrompt(
    server: McpContext,
    prompt: McpPrompt,
    values: Record<string, string>
  ): Promise<void> {
    if (agentId === undefined) return;
    const persona_id = agentId;
    const scope = currentScope();
    try {
      const inserted = promptInsert(
        await getMcpPrompt(server.integration_id, {
          persona_id,
          name: prompt.name,
          arguments: values,
        }),
        (role) => (role === "user" ? t("roles.user") : t("roles.assistant"))
      );
      const linked = await Promise.all(
        inserted.linkedUris.map(async (uri) =>
          resourceFiles(
            await readMcpResource(server.integration_id, { persona_id, uri })
          )
        )
      );
      if (currentScope() !== scope) {
        toast.error(t("toasts.chatChanged"));
        return;
      }
      if (inserted.text) onInsertPrompt(inserted.text);
      attach([...inserted.files, ...linked.flat()]);
    } catch (error) {
      toast.error(t("toasts.promptFailed", { error: errorText(error) }));
    }
  }

  return { servers, attachResource, runPrompt };
}

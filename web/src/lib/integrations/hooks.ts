"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { toast, type ToastAction } from "@opal/layouts";
import { SvgPlus, SvgSettings } from "@opal/icons";
import {
  errorHandlingFetcher,
  skipRetryOnAuthError,
  fetchErrorDetail,
} from "@/lib/fetcher";
import { refreshSkillLists } from "@/lib/skills/cache";
import {
  testIntegrationConnection,
  updateIntegration,
} from "@/lib/integrations/svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useAvailableTools } from "@/lib/tools/hooks";
import { withChatAccess } from "@/lib/integrations/chat";
import { connectStep } from "@/lib/integrations/connect";
import { integrationDetailHref } from "@/lib/integrations/utils";
import {
  useIntegrationConnect,
  useIntegrationDisconnect,
} from "@/sections/plugins/IntegrationConnectButton";
import type {
  RequestedServer,
  AdminIntegration,
  AdminIntegrationDetail,
  AgentCatalogIntegration,
  IntegrationActionsResponse,
  CatalogIntegrationView,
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
      mutate(SWR_KEYS.playgroundCaps),
      withSkills ? refreshSkillLists(mutate) : mutate(SWR_KEYS.integrations),
    ]);
  }, [mutate, withSkills]);
}

/** Refreshes each cache that a change to one integration can change: the
 * lists of `useRefreshIntegrationLists` and its admin detail. */
export function useRefreshIntegration(id: number): () => Promise<void> {
  const { mutate } = useSWRConfig();
  const refreshLists = useRefreshIntegrationLists();
  return useCallback(async () => {
    await Promise.all([refreshLists(), mutate(SWR_KEYS.adminIntegration(id))]);
  }, [refreshLists, mutate, id]);
}

/** Saves the description of an integration and reports the result. A failed
 * save throws again, so the editor can stay open with its draft. */
export function useSaveIntegrationDescription(
  id: number
): (description: string | null) => Promise<void> {
  const t = useTranslations("admin.integrations.detail.overview");
  const { mutate } = useSWRConfig();
  const refreshIntegration = useRefreshIntegration(id);

  return async function saveDescription(description) {
    let saved: AdminIntegrationDetail;
    try {
      saved = await updateIntegration(id, { description });
    } catch (error) {
      toast.error(fetchErrorDetail(error) ?? t("saveFailed"));
      throw error;
    }
    // A refresh that fails keeps the old cached value, and the next edit
    // would start from it. So the caches get the saved value first.
    function withSaved<T extends { id: number; description: string | null }>(
      item: T
    ): T {
      return item.id === id
        ? { ...item, description: saved.description }
        : item;
    }
    const keep = { revalidate: false };
    await Promise.all([
      mutate<AdminIntegration[]>(
        SWR_KEYS.adminIntegrations,
        (list) => list?.map(withSaved),
        keep
      ),
      mutate<AdminIntegrationDetail>(
        SWR_KEYS.adminIntegration(id),
        (detail) => detail && withSaved(detail),
        keep
      ),
      mutate<MemberIntegration[]>(
        SWR_KEYS.integrations,
        (list) => list?.map(withSaved),
        keep
      ),
    ]);
    toast.success(t("descriptionSaved"));
    await refreshIntegration();
  };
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

interface ConnectionTestOptions {
  /** Offered when the test needs the user's own sign-in. */
  connectAction?: ToastAction;
  /** The integration, for the toast of one organization account that is
   * not connected or that the service refused. */
  integration?: Pick<
    AdminIntegrationDetail,
    "name" | "auth_mode" | "auth_method" | "organization_status"
  >;
  /** Opens the Configuration tab, where a manager connects the
   * organization account. */
  openConfiguration?: () => void;
}

/** Runs a connection test and shows its result in a toast. `running` holds
 * the id of the tested action, `"all"` for the whole integration, or null.
 * A test of an MCP server loads its tools, so the detail and the actions
 * load again. A test that needs a sign-in is no failure: its toast is
 * informational and offers the next step. */
export function useConnectionTest(
  integrationId: number,
  options: ConnectionTestOptions = {}
) {
  const t = useTranslations("admin.integrations.detail");
  const { mutate } = useSWRConfig();
  const refreshIntegration = useRefreshIntegration(integrationId);
  const [running, setRunning] = useState<number | "all" | null>(null);
  // A test that starts on page load ends after the user's integrations load.
  const latestOptions = useRef(options);
  useEffect(() => {
    latestOptions.current = options;
  });

  function withDismiss(action: ToastAction, id: () => string): ToastAction {
    return {
      ...action,
      showLabel: true,
      onClick: () => {
        toast.dismiss(id());
        action.onClick();
      },
    };
  }

  function notConnected(detail: string | undefined) {
    const { connectAction, integration, openConfiguration } =
      latestOptions.current;
    let id = "";
    if (integration?.auth_mode === "shared") {
      const refused =
        integration.organization_status?.state === "needs_reconnect";
      id = toast.info(
        refused
          ? t("testRefused", {
              name: integration.name,
              method: integration.auth_method ?? "none",
            })
          : t("testOrganizationFirst"),
        {
          action:
            openConfiguration &&
            withDismiss(
              {
                icon: SvgSettings,
                label: t("actions.connectFirst.open"),
                onClick: openConfiguration,
              },
              () => id
            ),
        }
      );
      return;
    }
    // With Connect on offer, the detail says the title again; without it,
    // the detail says why the account cannot connect.
    id = toast.info(t("testResult", { outcome: "not_connected" }), {
      description: connectAction ? undefined : detail,
      action: connectAction && withDismiss(connectAction, () => id),
    });
  }

  async function run(actionId?: number): Promise<void> {
    setRunning(actionId ?? "all");
    try {
      const result = await testIntegrationConnection(integrationId, actionId);
      const description = result.detail ?? undefined;
      if (result.outcome === "passed")
        toast.success(
          actionId !== undefined
            ? t("testActionPassed")
            : t("testResult", {
                outcome: "passed",
                count: result.action_count,
              })
        );
      else if (result.outcome === "not_connected") notConnected(description);
      else if (result.outcome === "no_safe_call")
        toast.info(t("testResult", { outcome: "no_safe_call" }), {
          description,
        });
      else if (
        // A 401 refuses the key or sign-in. A 403 refuses only this call:
        // the key can lack permission for it.
        (result.status_code === 401 || result.status_code === 403) &&
        latestOptions.current.integration?.auth_method != null
      ) {
        const integration = latestOptions.current.integration;
        toast.error(
          t(result.status_code === 401 ? "testRefused" : "testForbidden", {
            name: integration.name,
            method: integration.auth_method ?? "none",
          })
        );
      } else if (result.status_code == null && description !== undefined)
        // The detail says what failed; a title would say it again.
        toast.error(description);
      else
        toast.error(
          t("testResult", {
            outcome: "failed",
            status: result.status_code ?? "none",
          }),
          { description }
        );
    } catch (testError) {
      toast.error(fetchErrorDetail(testError) ?? t("loadFailed"));
    } finally {
      setRunning(null);
    }
    await Promise.all([
      refreshIntegration(),
      mutate(SWR_KEYS.adminIntegrationActions(integrationId)),
    ]);
  }

  return { running, run };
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

/** The entries of the Onyx integration catalog. A caller who can add
 * integrations can set up each entry, as many times as needed. */
export function useIntegrationCatalog(enabled = true) {
  return useSWR<CatalogIntegrationView[], Error>(
    enabled ? SWR_KEYS.integrationCatalog : null,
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
      .map(withChatAccess)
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

/** Connect of the admin's own account, for a control outside the header. */
export interface MyAccountConnect {
  busy: boolean;
  connect: () => void;
}

/** The admin's own sign-in: none to make, connected, or not yet made. */
export type MyAccountState =
  | { kind: "none" }
  | {
      kind: "connected";
      required: boolean;
      /** The installed plugins that need the integration. */
      usedByPlugins: string[];
      disconnecting: boolean;
      disconnect: () => void;
    }
  | { kind: "sign_in"; busy: boolean; connect: () => void };

/** What `useMyAccountConnection` returns. */
export interface MyAccountConnection {
  account: MyAccountState;
  connectAction: ToastAction | undefined;
  connection: MyAccountConnect | undefined;
  dialog: ReactNode;
  /** Goes on the element around Connect; focus returns to it when the key
   * form closes. */
  focusRef: RefObject<HTMLSpanElement | null>;
}

/**
 * The admin's own account on an integration where each user signs in, on
 * the admin page: the same Connect and Disconnect as Customize. While the
 * admin is not connected, `connectAction` offers Connect in a toast and
 * `connection` offers it to other controls. Render `dialog` once.
 */
export function useMyAccountConnection(
  integrationId: number
): MyAccountConnection {
  const t = useTranslations("admin.integrations.detail.myAccount");
  const { mutate } = useSWRConfig();
  const refreshIntegration = useRefreshIntegration(integrationId);
  const { data } = useMemberIntegrations();
  const integration = data?.find((item) => item.id === integrationId);
  // A connect loads the actions of the account, so the Actions tab reads
  // them again.
  async function refresh() {
    await Promise.all([
      refreshIntegration(),
      mutate(SWR_KEYS.adminIntegrationActions(integrationId)),
    ]);
  }
  const { busy, connect, focusRef, dialog } = useIntegrationConnect(
    integration,
    {
      returnPath: integrationDetailHref(integrationId),
      onConnected: () => void refresh(),
    }
  );
  const { disconnecting, disconnect } = useIntegrationDisconnect(
    integration,
    refresh
  );

  const ownSignIn =
    !!integration &&
    integration.auth_mode === "individual" &&
    (integration.auth_method === "oauth2" ||
      integration.auth_method === "api_key") &&
    integration.access.state !== "not_available";
  const none: MyAccountConnection = {
    account: { kind: "none" },
    connectAction: undefined,
    connection: undefined,
    dialog,
    focusRef,
  };
  if (!integration || !ownSignIn) return none;

  if (integration.access.state === "connected") {
    return {
      ...none,
      account: {
        kind: "connected",
        required: integration.access.required,
        usedByPlugins: integration.used_by_plugins,
        disconnecting,
        disconnect,
      },
    };
  }
  if (connectStep(integration) !== "sign_in") return none;
  return {
    account: { kind: "sign_in", busy, connect },
    connectAction: {
      icon: SvgPlus,
      label: t("connect"),
      showLabel: true,
      onClick: connect,
    },
    connection: { busy, connect },
    dialog,
    focusRef,
  };
}

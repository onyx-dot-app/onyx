"use client";
import { pendingExample, useSeedRows, useSeeds } from "@/lib/dev/hooks";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import {
  Button,
  Text,
  type DropdownMenuItem,
  type DropdownView,
} from "@opal/components";
import {
  ConfirmationModalLayout,
  Section,
  toast,
  type ToastAction,
} from "@opal/layouts";
import {
  SvgLink,
  SvgPlus,
  SvgSettings,
  SvgUnplug,
  SvgXCircle,
} from "@opal/icons";
import { IconLoader } from "@opal/loaders";
import { useNavigation } from "@opal/navigation";
import { customizeTabHref } from "@/lib/customize/paths";
import { useAppPosition } from "@/lib/navigation/hooks";
import {
  errorHandlingFetcher,
  skipRetryOnAuthError,
  fetchErrorDetail,
} from "@/lib/fetcher";
import { refreshSkillLists } from "@/lib/skills/cache";
import {
  deleteIntegration,
  deleteUserConnection,
  setIntegrationEnabled,
  startUserOAuth,
  testIntegrationConnection,
  updateIntegration,
} from "@/lib/integrations/svc";
import {
  oauthFailureMessage,
  opensOAuthInSystemBrowser,
} from "@/lib/oauth/launch";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  useAvailableTools,
  type ToolConfigurationHandle,
} from "@/lib/tools/hooks";
import { noProp } from "@/lib/utils";
import { withChatAccess } from "@/lib/integrations/chat";
import {
  connectStep,
  connectWithOAuth,
  RedirectRefusedError,
} from "@/lib/integrations/connect";
import {
  integrationDetailHref,
  type ConfigurationTargets,
  type IntegrationConfigurationSection,
} from "@/lib/integrations/utils";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { needUnmet } from "@/lib/plugins/needs";
import {
  INTEGRATION_STATE_REASONS,
  type IntegrationStateReason,
  type RequestedServer,
  type AdminIntegration,
  type AdminIntegrationDetail,
  type AgentCatalogIntegration,
  type IntegrationActionsResponse,
  type CatalogIntegrationView,
  type MemberActionPolicies,
  type MemberIntegration,
  type IntegrationUpdate,
} from "@/lib/integrations/types";
import type {
  MemberIntegrationState,
  PluginNeedState,
} from "@onyx-ai/shared/api";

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

export interface IntegrationDeleteOptions {
  integration: Pick<AdminIntegration, "id" | "name">;
  /** The user's own private integration, on the member route. */
  own?: boolean;
  /** Runs after a delete, for example to leave the deleted integration's page. */
  onDeleted?: () => void;
}

/** Delete of an integration after a confirmation that names it: `ask`
 * opens the confirmation, and `modal` renders it. */
export function useIntegrationDelete({
  integration,
  own = false,
  onDeleted,
}: IntegrationDeleteOptions) {
  const t = useTranslations("admin.integrations.detail.overview");
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  async function remove() {
    setBusy(true);
    try {
      await deleteIntegration(integration.id, own);
      await refreshIntegrationLists();
      toast.success(t("deleted", { name: integration.name }));
      setConfirmDelete(false);
      onDeleted?.();
    } catch (failure) {
      toast.error(fetchErrorDetail(failure) ?? t("deleteFailed"));
    } finally {
      setBusy(false);
    }
  }

  return {
    busy,
    ask: () => setConfirmDelete(true),
    modal: confirmDelete && (
      <ConfirmationModalLayout
        icon={SvgXCircle}
        color="error"
        title={t("delete.confirmTitle", { name: integration.name })}
        onClose={busy ? undefined : () => setConfirmDelete(false)}
        submit={
          <Button
            variant="danger"
            disabled={busy}
            onClick={() => void remove()}
          >
            {t("delete.confirm")}
          </Button>
        }
      >
        {t("delete.confirmDescription")}
      </ConfirmationModalLayout>
    ),
  };
}

/** Refreshes each cache that a change to one integration can change: the
 * lists of `useRefreshIntegrationLists`, its admin detail and its member
 * configuration. */
export function useRefreshIntegration(id: number): () => Promise<void> {
  const { mutate } = useSWRConfig();
  const refreshLists = useRefreshIntegrationLists();
  return useCallback(async () => {
    await Promise.all([
      refreshLists(),
      mutate(SWR_KEYS.adminIntegration(id)),
      mutate(SWR_KEYS.integrationConfiguration(id)),
    ]);
  }, [refreshLists, mutate, id]);
}

/** Saves a change to an integration, through the member route for the
 * user's own private integration. A new config loads the actions again.
 * When it resolves, the refetched integration has the saved values. */
export function useSaveIntegration(
  id: number,
  own: boolean
): (update: IntegrationUpdate) => Promise<AdminIntegrationDetail> {
  const { mutate } = useSWRConfig();
  const refresh = useRefreshIntegration(id);
  return async (update) => {
    const saved = await updateIntegration(id, update, own);
    // A new config or a connected organization key loads the actions.
    if (update.config || update.organization_fields)
      await mutate(
        own
          ? SWR_KEYS.integrationActionPolicies(id)
          : SWR_KEYS.adminIntegrationActions(id)
      );
    await refresh();
    return saved;
  };
}

/** Renames an integration from its page title. Resolves to the error that
 * the title field shows, such as for an empty name, or to null once saved. */
export function useRenameIntegration(
  id: number,
  own: boolean
): (name: string) => Promise<string | null> {
  const t = useTranslations("admin.integrations");
  const save = useSaveIntegration(id, own);
  return async (name) => {
    if (!name.trim()) return t("add.name.required");
    try {
      await save({ name: name.trim() });
      toast.success(t("detail.configuration.saved", { part: "details" }));
      return null;
    } catch (error) {
      return fetchErrorDetail(error) ?? t("detail.configuration.saveFailed");
    }
  };
}

/** The settings of the user's own private integration, through the member
 * route. Null skips the fetch. */
export function useOwnIntegrationConfiguration(id: number | null) {
  return useSWR<AdminIntegrationDetail, Error>(
    id === null ? null : SWR_KEYS.integrationConfiguration(id),
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
}

/** Opens a page's Configuration tab at one section: it scrolls the section
 * card to the top of the page and focuses the section's target. A page
 * that shows another tab switches first. The request waits until the tab
 * shows and the target exists, as when the tab still loads its data. Each
 * section passes `target(section)` as the ref of its target. */
export function useOpenConfiguration(
  onConfiguration: boolean,
  showConfiguration: () => void
) {
  const targets = useRef<ConfigurationTargets>({});
  const pending = useRef<IntegrationConfigurationSection | null>(null);
  const shown = useRef(onConfiguration);

  function focusPending() {
    const section = pending.current;
    const element = section === null ? null : targets.current[section];
    if (!element || !shown.current) return;
    pending.current = null;
    // The whole card scrolls into view, also for a field inside it, so the
    // field's label stays visible. DetailSection marks the card.
    (element.closest("[data-detail-section]") ?? element).scrollIntoView({
      block: "start",
      behavior: "smooth",
    });
    element.focus({ preventScroll: true });
  }

  useEffect(() => {
    shown.current = onConfiguration;
    focusPending();
  }, [onConfiguration]);

  function target(section: IntegrationConfigurationSection) {
    return (element: HTMLElement | null) => {
      targets.current[section] = element;
      focusPending();
    };
  }

  function openConfiguration(section: IntegrationConfigurationSection) {
    pending.current = section;
    // A toast keeps the callback of an older render, so read the tab now.
    if (shown.current) focusPending();
    else showConfiguration();
  }

  return { target, openConfiguration };
}

/** Signs the user in to their own new integration, in the tab that the Add
 * click opened. The sign-in goes on in that tab while the page goes to the
 * integration, and the lists and actions refresh when it ends. Without a
 * tab, it continues in this tab and resolves "redirected". */
export function useSignInToOwnIntegration(): (
  created: { id: number; name: string },
  returnPath: string,
  popup: Window | null
) => Promise<"redirected" | "continue"> {
  const t = useTranslations("plugins.member.connection");
  const { mutate } = useSWRConfig();
  const refreshIntegrationLists = useRefreshIntegrationLists();
  return async function signIn(created, returnPath, popup) {
    const signedIn = connectWithOAuth(
      (path) => startUserOAuth(created.id, path),
      returnPath,
      undefined,
      popup
    ).catch((error: unknown) => {
      const message = oauthFailureMessage(error, t("failed"));
      if (message) toast.error(message);
      return null;
    });
    void signedIn.then(async (result) => {
      if (result === "connected")
        toast.success(t("connected", { name: created.name }));
      // The integration's page opened before the sign-in ended, so its
      // actions are from before the connection.
      await Promise.all([
        refreshIntegrationLists(),
        mutate(SWR_KEYS.integrationActionPolicies(created.id)),
      ]);
    });
    if (popup || opensOAuthInSystemBrowser()) return "continue";
    return (await signedIn) === "redirected" ? "redirected" : "continue";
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

/** Whether the user can change or delete an integration on the member
 * routes: their own private integration, with create:integrations outright.
 * Customize changes only these, for a manager too. */
export function useOwnsPrivateIntegration(
  integration: Pick<MemberIntegration, "private_to_you"> | undefined
): boolean {
  const { isGlobalHolder: canCreate } = usePermissionAuthority(
    Permission.CREATE_INTEGRATIONS
  );
  return !!integration?.private_to_you && canCreate;
}

export function useMemberIntegrations(
  enabled = true,
  {
    includeExamples = false,
    detailId,
  }: { includeExamples?: boolean; detailId?: number } = {}
) {
  const result = useSWR<MemberIntegration[], Error>(
    enabled ? SWR_KEYS.integrations : null,
    errorHandlingFetcher,
    { onErrorRetry: skipRetryOnAuthError }
  );
  const context = useSeeds();
  const examples = context.integrations;
  const seeds = enabled && includeExamples ? examples : undefined;
  const data = useSeedRows(seeds ? result.data : undefined, seeds);
  const pending = pendingExample(context, detailId);
  if (pending) return { ...result, ...pending };
  return seeds ? { ...result, data } : result;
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

/** The scopes that a sign-in with the organization's own client asks for,
 * for these products of a catalog entry, as the sign-in reads them. */
export function useCatalogSignInScopes(
  catalogKey: string,
  productKeys: readonly string[],
  enabled: boolean
) {
  return useSWR<string[], Error>(
    enabled && productKeys.length > 0
      ? SWR_KEYS.catalogSignInScopes(catalogKey, productKeys)
      : null,
    errorHandlingFetcher,
    // A read can call the vendor's servers, and the scopes do not change
    // while the admin switches to the vendor's console and back.
    { onErrorRetry: skipRetryOnAuthError, revalidateOnFocus: false }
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

/** The user's integrations among `ids`, as chat can use them, by name. A
 * prompt field's `/` menu offers the connected ones. */
export function useIntegrationsById(
  ids: readonly number[]
): MemberIntegration[] {
  const { data } = useMemberIntegrations(ids.length > 0);
  const idsKey = ids.join(",");
  return useMemo(() => {
    const wanted = new Set(idsKey.split(",").map(Number));
    return (data ?? [])
      .filter((integration) => wanted.has(integration.id))
      .map(withChatAccess)
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [data, idsKey]);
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

/** One sentence on why the user is not connected, or null. Not available
 * always says what to ask the admin. A code that this client does not know
 * shows the service's message. */
export function useMemberReason() {
  const t = useTranslations("integrations.state");
  return useCallback(
    (access: {
      state: MemberIntegrationState | PluginNeedState;
      reason?: IntegrationStateReason | null;
      message?: string | null;
    }): string | null => {
      if (!needUnmet(access)) return null;
      // ICU select needs a known value; an unknown code reads as "other".
      const reason =
        access.reason != null &&
        INTEGRATION_STATE_REASONS.includes(access.reason)
          ? access.reason
          : "other";
      const text = t("memberReason", { reason });
      if (text) return text;
      if (reason === "other" && access.message) return access.message;
      return access.state === "not_available"
        ? t("memberReason", { reason: "not_set_up" })
        : null;
    },
    [t]
  );
}

export interface IntegrationConnectOptions {
  /** Where the OAuth callback returns when no waiting tab closes it. */
  returnPath: string;
  onConnected?: () => void;
  /** Called when a connect attempt fails or is abandoned. The attempt stays
   * busy until a returned promise settles. */
  onConnectFailed?: () => void | Promise<void>;
  /** Called before a blocked popup moves the sign-in to this tab. Returns
   * false to stay on the page. */
  onRedirect?: () => boolean | void;
}

/** The open API key form of a connect: the props of
 * `IntegrationCredentialsModal`. */
export interface CredentialsPrompt {
  integration: MemberIntegration;
  onClose: () => void;
  onConnected: () => void;
}

/** Refreshes the member list and the user's actions of one integration: a
 * connect or disconnect changes both, and the detail page shows its Actions
 * tab from the actions. */
function useRefreshMemberIntegration(): (id: number) => Promise<void> {
  const { mutate } = useSWRConfig();
  return async (id) => {
    await Promise.all([
      mutate(SWR_KEYS.integrations),
      mutate(SWR_KEYS.integrationActionPolicies(id)),
    ]);
  };
}

/** Connect: the user's own sign-in when the integration needs one (OAuth in
 * a new tab, or the API key form), which also turns it on for the user;
 * else it turns the integration on. A turn-on that leaves the integration
 * not connected takes the failed path with the server's reason. While
 * `credentials` is set, render `IntegrationCredentialsModal` with it, and
 * put `focusRef` on the element around the button that calls `connect`;
 * focus returns to it when the form closes. */
export function useIntegrationConnect(
  integration: MemberIntegration | undefined,
  {
    returnPath,
    onConnected,
    onConnectFailed,
    onRedirect,
  }: IntegrationConnectOptions
) {
  const t = useTranslations("plugins.member.connection");
  const memberReason = useMemberReason();
  const refreshIntegration = useRefreshMemberIntegration();
  const [busy, setBusy] = useState(false);
  const [credentialsOpen, setCredentialsOpen] = useState(false);
  const focusRef = useRef<HTMLSpanElement>(null);
  const name = integration?.name ?? "";

  async function refresh() {
    if (integration) await refreshIntegration(integration.id);
  }

  async function connected() {
    toast.success(t("connected", { name }));
    await refresh();
    onConnected?.();
  }

  async function failed() {
    await onConnectFailed?.();
    await refresh();
  }

  async function connect() {
    const step = integration && connectStep(integration);
    if (!integration || !step) return;
    setBusy(true);
    try {
      if (step === "turn_on") {
        const updated = await setIntegrationEnabled(integration.id, true);
        if (updated.access.state === "connected") await connected();
        else {
          toast.error(memberReason(updated.access) ?? t("failed"));
          await failed();
        }
      } else if (integration.auth_method === "api_key") {
        setCredentialsOpen(true);
      } else {
        // The sign-in tab opens inside the click, so a popup blocker does
        // not stop it.
        const result = await connectWithOAuth(
          (path) => startUserOAuth(integration.id, path),
          returnPath,
          onRedirect
        );
        if (result === "connected") await connected();
      }
    } catch (error) {
      if (error instanceof RedirectRefusedError)
        toast.error(t("redirectRefused", { name }));
      else {
        const message = oauthFailureMessage(error, t("failed"));
        if (message) toast.error(message);
      }
      await failed();
    } finally {
      setBusy(false);
    }
  }

  const credentials: CredentialsPrompt | null =
    credentialsOpen && integration
      ? {
          integration,
          onClose: () => {
            setCredentialsOpen(false);
            setBusy(true);
            void failed().finally(() => {
              setBusy(false);
              window.requestAnimationFrame(() =>
                focusRef.current?.querySelector("button")?.focus()
              );
            });
          },
          onConnected: () => {
            setCredentialsOpen(false);
            void connected();
          },
        }
      : null;

  return {
    busy,
    connect: () => void connect(),
    focusRef,
    credentials,
  };
}

/** Disconnect: the server turns the integration off for the user and
 * deletes the user's own sign-in. `onDisconnected` runs after a success.
 * While enabled plugins use the integration, `modal` asks the user to
 * confirm first and names those plugins. */
export function useIntegrationDisconnect(
  integration: MemberIntegration | undefined,
  onDisconnected?: () => void | Promise<void>
) {
  const t = useTranslations("plugins.member.connection");
  const format = useFormatter();
  const refreshIntegration = useRefreshMemberIntegration();
  const [disconnecting, setDisconnecting] = useState(false);
  const [confirming, setConfirming] = useState(false);
  async function disconnect() {
    if (!integration) return;
    setDisconnecting(true);
    try {
      await deleteUserConnection(integration.id);
      toast.success(t("disconnected", { name: integration.name }));
      setConfirming(false);
      await onDisconnected?.();
    } catch (error) {
      toast.error(fetchErrorDetail(error) ?? t("disconnectFailed"));
    } finally {
      await refreshIntegration(integration.id);
      setDisconnecting(false);
    }
  }
  const plugins = integration?.used_by_plugins ?? [];
  return {
    disconnecting,
    disconnect: () =>
      plugins.length > 0 ? setConfirming(true) : void disconnect(),
    modal: confirming && integration && (
      <ConfirmationModalLayout
        icon={SvgUnplug}
        title={t("disconnectConfirm.title", { name: integration.name })}
        onClose={disconnecting ? undefined : () => setConfirming(false)}
        submit={
          <Button disabled={disconnecting} onClick={() => void disconnect()}>
            {t("disconnect.label")}
          </Button>
        }
      >
        {t("disconnectConfirm.description", {
          count: plugins.length,
          plugins: format.list(plugins),
          name: integration.name,
        })}
      </ConfirmationModalLayout>
    ),
  };
}

/** Connect of the admin's own account, for a control outside the header. */
export interface MyAccountConnect {
  busy: boolean;
  connect: () => void;
}

/** The user's own connection to an integration: nothing Connect can do,
 * connected, or not connected with Connect as the next step. `busy` is true
 * while a Connect or a Disconnect is in flight: its refresh can change the
 * kind before the request ends. */
export type OwnConnection =
  | { kind: "none" }
  | {
      kind: "connected";
      required: boolean;
      busy: boolean;
      disconnect: () => void;
    }
  | { kind: "connect"; busy: boolean; connect: () => void };

/** What `useMyAccountConnection` returns. */
export interface MyAccountConnection {
  account: OwnConnection;
  connectAction: ToastAction | undefined;
  connection: MyAccountConnect | undefined;
  /** The open API key form: render `IntegrationCredentialsModal` with it. */
  credentials: CredentialsPrompt | null;
  /** Goes on the element around Connect; focus returns to it when the key
   * form closes. */
  focusRef: RefObject<HTMLSpanElement | null>;
  /** The confirmation of a Disconnect that plugins use: render it once. */
  disconnectModal: ReactNode;
}

/**
 * The admin's own account on an integration where each user signs in, on
 * the admin page: the same Connect and Disconnect as Customize. While the
 * admin is not connected, `connectAction` offers Connect in a toast and
 * `connection` offers it to other controls. Render the key form of
 * `credentials` once.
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
  const { busy, connect, focusRef, credentials } = useIntegrationConnect(
    integration,
    {
      returnPath: integrationDetailHref(integrationId),
      onConnected: () => void refresh(),
    }
  );
  const {
    disconnecting,
    disconnect,
    modal: disconnectModal,
  } = useIntegrationDisconnect(integration, refresh);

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
    credentials,
    focusRef,
    disconnectModal,
  };
  if (!integration || !ownSignIn) return none;

  if (integration.access.state === "connected") {
    return {
      ...none,
      account: {
        kind: "connected",
        required: integration.access.required,
        busy: busy || disconnecting,
        disconnect,
      },
    };
  }
  if (connectStep(integration) !== "sign_in") return none;
  return {
    account: { kind: "connect", busy: busy || disconnecting, connect },
    connectAction: {
      icon: SvgPlus,
      label: t("connect"),
      showLabel: true,
      onClick: connect,
    },
    connection: { busy, connect },
    credentials,
    focusRef,
    disconnectModal,
  };
}

export interface ChatIntegrationsViewOptions {
  agentId: number;
  toolConfiguration: ToolConfigurationHandle;
  /** The integrations a chat of the agent uses for the user. */
  catalog: AgentChatIntegrations;
  disabled?: boolean;
  /** A click on a row: mentions the integration in the message. */
  onPick: (integration: MemberIntegration) => void;
}

/**
 * The view of the tools dropdown that lists the connected integrations a
 * chat of the agent uses. A click mentions one in the message. Customize
 * turns an integration on or off; a chat has no switch of its own.
 */
export function useChatIntegrationsView({
  agentId,
  toolConfiguration,
  catalog,
  disabled = false,
  onPick,
}: ChatIntegrationsViewOptions): DropdownView {
  const t = useTranslations("plugins.chat.popover");
  const tCommon = useTranslations("common");
  const { integrations, isLoading, error, refresh } = catalog;
  const appPosition = useAppPosition();
  const browseHref = useNavigation().linkTo(
    customizeTabHref("integrations")
  ).href;
  const [search, setSearch] = useState("");

  const connected = integrations.filter(
    (integration) => integration.status.state === "connected"
  );
  // As the dropdown reads its search text: trimmed, with no case.
  const query = search.trim().toLocaleLowerCase();
  const matching = connected.filter((integration) =>
    integration.name.toLocaleLowerCase().includes(query)
  );

  function note(id: string, text: string): DropdownMenuItem {
    return {
      kind: "custom",
      id,
      pinned: true,
      disabled: true,
      render: ({ props }) => (
        <Section alignItems="start" height="auto" padding={2} {...props}>
          <Text as="p" font="secondary-body" color="text-03">
            {text}
          </Text>
        </Section>
      ),
    };
  }

  const items: DropdownMenuItem[] = [];
  if (isLoading) {
    items.push({
      kind: "custom",
      id: "loading",
      pinned: true,
      disabled: true,
      render: ({ props }) => (
        <Section
          flexDirection="row"
          justifyContent="start"
          height="auto"
          gap={2}
          padding={2}
          {...props}
        >
          <IconLoader size={16} />
          <Text as="p" font="secondary-body" color="text-03">
            {t("loading")}
          </Text>
        </Section>
      ),
    });
  }
  if (error) {
    items.push({
      kind: "custom",
      id: "error",
      pinned: true,
      keepOpen: true,
      onActivate: () => void refresh(),
      render: ({ props }) => (
        <Section
          alignItems="start"
          height="auto"
          gap={2}
          padding={2}
          {...props}
        >
          <Text as="p" font="secondary-body" color="status-error-05">
            {t("loadError")}
          </Text>
          <Button
            size="sm"
            prominence="secondary"
            onClick={noProp(() => void refresh())}
          >
            {t("retry.label")}
          </Button>
        </Section>
      ),
    });
  }
  for (const integration of connected) {
    items.push({
      kind: "action",
      id: `integration-${integration.id}`,
      title: integration.name,
      icon: SvgLink,
      disabled,
      onSelect: (views) => {
        views.close();
        onPick(integration);
      },
    });
  }
  if (!isLoading && !error && matching.length === 0) {
    items.push(note("empty", t(query ? "searchEmpty" : "empty")));
  }
  items.push({
    kind: "group",
    items: [
      {
        kind: "action",
        id: "browse",
        title: t("browse.label"),
        icon: SvgLink,
        pinned: true,
        href: browseHref,
        onSelect: () => {
          // A chat that is not saved yet keeps its tool choices for the
          // chat the user starts after the visit to Customize.
          if (appPosition.chat() === null) {
            toolConfiguration.handOffToNewChatWith(
              agentId,
              appPosition.project()
            );
          }
        },
      },
    ],
  });

  return {
    search: {
      placeholder: t("search.placeholder"),
      onChange: setSearch,
      back: tCommon("backButton.label"),
    },
    maxHeight: "20rem",
    items,
  };
}

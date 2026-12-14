"use client";

import { useEffect, useState } from "react";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import { useTranslations } from "next-intl";
import { Button, Card, InputTypeIn, MessageCard, Text } from "@opal/components";
import { ContentAction, Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlus, SvgRefreshCw } from "@opal/icons";
import { useScreenSize } from "@opal/hooks";
import PolicyEditor, {
  type PolicyEditorItem,
} from "@/sections/actions/PolicyEditor";
import PolicyToggle from "@/sections/actions/PolicyToggle";
import {
  useAdminIntegrationActions,
  useConnectionTest,
  type MyAccountConnect,
} from "@/lib/integrations/hooks";
import {
  refreshIntegrationActions,
  updateIntegrationActions,
} from "@/lib/integrations/svc";
import type {
  AdminIntegrationDetail,
  IntegrationActionView,
  IntegrationActionsResponse,
  IntegrationActionsUpdate,
  EffectivePolicy,
  PolicyValue,
} from "@/lib/integrations/types";
import { savedPolicy } from "@/lib/integrations/utils";
import { fetchErrorDetail } from "@/lib/fetcher";

interface Draft {
  defaultPolicy: PolicyValue | null;
  /** By action id. */
  actions: Record<number, PolicyValue | null>;
}

function savedOrNull(value: EffectivePolicy | null): PolicyValue | null {
  return value === null ? null : savedPolicy(value);
}

const withoutPeriod = (text: string) => text.replace(/\.$/, "");

function savedDraft(data: IntegrationActionsResponse): Draft {
  return {
    defaultPolicy: savedOrNull(data.default_policy),
    actions: Object.fromEntries(
      data.actions.map((action) => [
        action.id,
        savedOrNull(action.admin_policy),
      ])
    ),
  };
}

/** The saved values with the admin's edits on top. A revalidation of `data`
 * shows the newer values of the rows the admin did not edit. */
function withEdits(saved: Draft, edits: IntegrationActionsUpdate): Draft {
  return {
    defaultPolicy:
      edits.default_policy === undefined
        ? saved.defaultPolicy
        : edits.default_policy,
    actions: { ...saved.actions, ...edits.actions },
  };
}

/** The edits that differ from the saved values. A save sends only these, so a
 * save from a stale page keeps the newer settings of the other rows. */
function changes(
  edits: IntegrationActionsUpdate,
  saved: Draft
): IntegrationActionsUpdate {
  const update: IntegrationActionsUpdate = {
    actions: Object.fromEntries(
      Object.entries(edits.actions).filter(
        ([id, value]) =>
          id in saved.actions && value !== saved.actions[Number(id)]
      )
    ),
  };
  if (
    edits.default_policy !== undefined &&
    edits.default_policy !== saved.defaultPolicy
  )
    update.default_policy = edits.default_policy;
  return update;
}

function hasChanges(update: IntegrationActionsUpdate): boolean {
  return (
    update.default_policy !== undefined ||
    Object.keys(update.actions).length > 0
  );
}

interface IntegrationActionsTabProps {
  integration: AdminIntegrationDetail;
  onOpenConfiguration: () => void;
  /** Connect of the admin's own account, while it is not connected. */
  myAccount?: MyAccountConnect;
}

export default function IntegrationActionsTab({
  integration,
  onOpenConfiguration,
  myAccount,
}: IntegrationActionsTabProps) {
  const t = useTranslations("admin.integrations.detail.actions");
  const { data, error, isLoading, mutate } = useAdminIntegrationActions(
    integration.id
  );
  const [edits, setEdits] = useState<IntegrationActionsUpdate>({
    actions: {},
  });
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const connectionTest = useConnectionTest(integration.id, {
    integration,
    openConfiguration: onOpenConfiguration,
  });
  const detailCopy = useTranslations("admin.integrations.detail");
  const myAccountCopy = useTranslations("admin.integrations.detail.myAccount");
  // On a phone, the names of the choices leave no room for the action names.
  const { isMobile } = useScreenSize();
  // An edit that newer saved values already match is dropped, so a later
  // change of that row is not covered by it.
  useEffect(() => {
    if (data) setEdits((previous) => changes(previous, savedDraft(data)));
  }, [data]);
  const readOnly = !integration.can_manage;
  const isMcp = integration.shape === "mcp_server";
  const dirty = data ? hasChanges(changes(edits, savedDraft(data))) : false;
  const unsavedChanges = useUnsavedChangesGuard({ isDirty: dirty });

  if (isLoading) return <IconLoader />;
  if (error || !data)
    return (
      <Section alignItems="start" gap={2} height="auto">
        <MessageCard variant="error" title={t("loadFailed")} />
        <Button prominence="secondary" onClick={() => void mutate()}>
          {t("retry")}
        </Button>
      </Section>
    );

  const saved = savedDraft(data);
  const current = withEdits(saved, edits);

  // An edit back to the saved value is dropped, so a later revalidation
  // shows the newer value of that row and a save leaves it as it is.
  function setDraft(next: Draft) {
    setEdits(
      changes(
        { default_policy: next.defaultPolicy, actions: next.actions },
        saved
      )
    );
  }

  function applied(
    action: IntegrationActionView,
    value: EffectivePolicy
  ): EffectivePolicy {
    return action.always_asks && value === "allow" ? "ask" : value;
  }

  function fallback(action: IntegrationActionView): EffectivePolicy {
    return applied(action, current.defaultPolicy ?? action.default_policy);
  }

  // An unavailable action is hidden; a save leaves its setting as it is.
  const listed = data.actions.filter((action) => action.available);
  // Two products of one app can have actions with the same name; only those
  // names show their product.
  const productNames = new Map<number, string>(
    integration.config.shape === "mcp_server"
      ? integration.config.products.flatMap((product) =>
          product.mcp_server_id == null
            ? []
            : [[product.mcp_server_id, product.name] as const]
        )
      : []
  );
  const nameCounts = new Map<string, number>();
  for (const action of listed)
    nameCounts.set(
      action.display_name,
      (nameCounts.get(action.display_name) ?? 0) + 1
    );
  function nameOf(action: IntegrationActionView): string {
    const product =
      action.mcp_server_id == null
        ? undefined
        : productNames.get(action.mcp_server_id);
    return product && (nameCounts.get(action.display_name) ?? 0) > 1
      ? `${action.display_name} (${product})`
      : action.display_name;
  }
  const search = query.trim().toLocaleLowerCase();
  const shown = listed.filter((action) =>
    `${nameOf(action)} ${action.description ?? ""}`
      .toLocaleLowerCase()
      .includes(search)
  );
  const readActions = shown.filter((action) => action.read_only === true);
  const writeActions = shown.filter((action) => action.read_only === false);
  const otherActions = shown.filter((action) => action.read_only === null);

  function items(actions: IntegrationActionView[]): PolicyEditorItem[] {
    return actions.map((action) => ({
      id: String(action.id),
      name: nameOf(action),
      description:
        action.description &&
        withoutPeriod(action.description) !== withoutPeriod(action.display_name)
          ? action.description
          : "",
      defaultPolicy: fallback(action),
      disabledPolicies: action.always_asks ? ["allow"] : undefined,
      note: action.always_asks
        ? t("alwaysAsks")
        : (current.actions[action.id] ?? null) === null
          ? t("usesDefault")
          : t("setByAdmin"),
    }));
  }

  function policies(
    actions: IntegrationActionView[]
  ): Record<string, EffectivePolicy> {
    return Object.fromEntries(
      actions.flatMap((action) => {
        const value = current.actions[action.id];
        return value ? [[String(action.id), applied(action, value)]] : [];
      })
    );
  }

  function changeGroup(
    actions: IntegrationActionView[],
    next: Record<string, EffectivePolicy>
  ) {
    setDraft({
      ...current,
      actions: {
        ...current.actions,
        ...Object.fromEntries(
          actions.map((action) => [action.id, next[String(action.id)] ?? null])
        ),
      },
    });
  }

  function resetGroup(actions: IntegrationActionView[]) {
    setDraft({
      ...current,
      actions: {
        ...current.actions,
        ...Object.fromEntries(actions.map((action) => [action.id, null])),
      },
    });
  }

  async function save() {
    setBusy(true);
    try {
      const next = await updateIntegrationActions(
        integration.id,
        changes(edits, saved)
      );
      await mutate(next, { revalidate: false });
      setEdits({ actions: {} });
      toast.success(t("saved"));
    } catch (saveError) {
      toast.error(fetchErrorDetail(saveError) ?? t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function refresh() {
    setBusy(true);
    try {
      const next = await refreshIntegrationActions(integration.id);
      await mutate(next, { revalidate: false });
      toast.success(t("refreshed"));
    } catch (refreshError) {
      toast.error(fetchErrorDetail(refreshError) ?? t("refreshFailed"));
    } finally {
      setBusy(false);
    }
  }

  const individual = integration.auth_mode === "individual";
  // After the admin disconnects, the stored actions are from the old
  // sign-in: the tab asks for a new one, as before the first connect. A
  // connected account with no actions keeps Refresh.
  const waitingForConnection =
    isMcp &&
    integration.auth_mode !== "none" &&
    (individual
      ? myAccount !== undefined
      : listed.length === 0 &&
        integration.organization_status?.state !== "connected");

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      <Section
        flexDirection="row"
        justifyContent={
          listed.length > 0 && !waitingForConnection ? "between" : "end"
        }
        gap={2}
        wrap
        height="auto"
      >
        {listed.length > 0 && !waitingForConnection && (
          <Section width="auto" height="auto">
            <InputTypeIn
              icon="search"
              aria-label={t("search")}
              placeholder={t("search")}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </Section>
        )}
        <Section flexDirection="row" width="auto" height="auto" gap={2}>
          {isMcp && !(waitingForConnection && individual) && (
            <Button
              prominence="secondary"
              icon={SvgRefreshCw}
              disabled={busy || readOnly || dirty}
              onClick={() => void refresh()}
            >
              {t("refresh")}
            </Button>
          )}
          <Button
            disabled={busy || readOnly || !dirty}
            onClick={() => void save()}
          >
            {busy ? t("saving") : t("save")}
          </Button>
        </Section>
      </Section>
      <Card padding={4}>
        <ContentAction
          font="main-ui-action"
          title={t("default.title")}
          description={
            current.defaultPolicy === null
              ? t("default.unset")
              : t("default.description")
          }
          padding={0}
          rightChildren={
            <Section flexDirection="row" width="auto" height="auto" gap={1}>
              {current.defaultPolicy !== null && (
                <Button
                  size="xs"
                  prominence="tertiary"
                  disabled={busy || readOnly}
                  onClick={() => setDraft({ ...current, defaultPolicy: null })}
                >
                  {t("default.clear")}
                </Button>
              )}
              <PolicyToggle
                label={t("default.title")}
                showLabels={!isMobile}
                disabled={busy || readOnly}
                value={current.defaultPolicy}
                onChange={(value) =>
                  setDraft({ ...current, defaultPolicy: value })
                }
              />
            </Section>
          }
        />
      </Card>
      {waitingForConnection ? (
        individual ? (
          <MessageCard
            variant="info"
            title={t("connectFirst.individualTitle")}
            rightChildren={
              myAccount && (
                <Button
                  prominence="secondary"
                  icon={myAccount.busy ? IconLoader : SvgPlus}
                  disabled={myAccount.busy}
                  onClick={myAccount.connect}
                >
                  {myAccountCopy("connect")}
                </Button>
              )
            }
          />
        ) : (
          <MessageCard
            variant="info"
            title={t("connectFirst.title")}
            description={t("connectFirst.description")}
            rightChildren={
              <Button prominence="secondary" onClick={onOpenConfiguration}>
                {t("connectFirst.open")}
              </Button>
            }
          />
        )
      ) : listed.length === 0 ? (
        <Text font="secondary-body" color="text-03">
          {t("empty")}
        </Text>
      ) : (
        <>
          {[
            {
              id: "read",
              title: t("readOnly"),
              actions: readActions,
            },
            {
              id: "write",
              title: t("write"),
              actions: writeActions,
            },
            {
              id: "other",
              title: t("other"),
              actions: otherActions,
            },
          ].map((group) =>
            group.actions.length === 0 ? null : (
              <Card key={group.id} padding={4}>
                <PolicyEditor
                  title={group.title}
                  disabled={busy || readOnly}
                  resetLabel={t("useDefaults")}
                  onReset={() => resetGroup(group.actions)}
                  items={items(group.actions)}
                  policies={policies(group.actions)}
                  onChange={(next) => changeGroup(group.actions, next)}
                  showLabels={!isMobile}
                  itemAction={(item) => {
                    const action = group.actions.find(
                      (candidate) => String(candidate.id) === item.id
                    );
                    return action?.can_test && !readOnly ? (
                      <Button
                        size="sm"
                        prominence="tertiary"
                        disabled={connectionTest.running !== null}
                        aria-label={detailCopy("testActionLabel", {
                          action: item.name,
                        })}
                        onClick={() => void connectionTest.run(action.id)}
                      >
                        {detailCopy("testRun")}
                      </Button>
                    ) : null;
                  }}
                />
              </Card>
            )
          )}
        </>
      )}
      <UnsavedChangesModal
        open={unsavedChanges.confirmationOpen}
        onCancel={unsavedChanges.cancelLeave}
        onDiscard={unsavedChanges.discardAndLeave}
      />
    </Section>
  );
}

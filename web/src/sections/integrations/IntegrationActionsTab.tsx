"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  InputSingleSelect,
  InputSwitch,
  MessageCard,
  Text,
  type TableColumn,
} from "@opal/components";
import { ContentAction, InputHorizontal, Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlus, SvgRefreshCw } from "@opal/icons";
import { useScreenSize } from "@opal/hooks";
import PolicyToggle, {
  usePolicyOptions,
} from "@/sections/actions/PolicyToggle";
import IntegrationActionsTable, {
  type ActionRow,
} from "@/sections/integrations/IntegrationActionsTable";
import DetailSection from "@/sections/customize/DetailSection";
import {
  useAdminIntegrationActions,
  useConnectionTest,
  useRefreshIntegration,
  type MyAccountConnect,
} from "@/lib/integrations/hooks";
import {
  refreshIntegrationActions,
  updateIntegration,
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
import {
  savedPolicy,
  type IntegrationConfigurationSection,
} from "@/lib/integrations/utils";
import { fetchErrorDetail } from "@/lib/fetcher";

/** The values that saves still in the queue will write, over the saved
 * ones. */
interface Unsaved {
  defaultPolicy?: PolicyValue | null;
  /** By action id. */
  actions: ReadonlyMap<number, PolicyValue | null>;
}

function savedOrNull(value: EffectivePolicy | null): PolicyValue | null {
  return value === null ? null : savedPolicy(value);
}

/** The bulk choice that clears the admin values of the selected actions. */
const USE_DEFAULTS = "defaults";

interface IntegrationActionsTabProps {
  integration: AdminIntegrationDetail;
  onOpenConfiguration: (section: IntegrationConfigurationSection) => void;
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
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [refreshing, setRefreshing] = useState(false);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [unsaved, setUnsaved] = useState<Unsaved>({ actions: new Map() });
  // Saves run one at a time in the order of the changes, so an older value
  // never lands after a newer one. Each compares with the latest saved
  // values when it runs.
  const queue = useRef<Promise<void>>(Promise.resolve());
  const latest = useRef(data);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the latest SWR values for queued saves that run after later renders
  useEffect(() => {
    latest.current = data;
  }, [data]);
  // The value being saved, shown until the saved integration loads.
  const [savingAlwaysAllow, setSavingAlwaysAllow] = useState<boolean | null>(
    null
  );
  const refreshIntegration = useRefreshIntegration(integration.id);
  const connectionTest = useConnectionTest(integration.id, {
    integration,
    // The organization account is set up in the Sign-in section.
    openConfiguration: () => onOpenConfiguration("signIn"),
  });
  const detailCopy = useTranslations("admin.integrations.detail");
  const myAccountCopy = useTranslations("admin.integrations.detail.myAccount");
  const policyOptions = usePolicyOptions();
  // On a phone, the names of the choices leave no room for the action names.
  const { isMobile } = useScreenSize();
  const readOnly = !integration.can_manage;
  const isMcp = integration.shape === "mcp_server";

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

  const defaultPolicy =
    unsaved.defaultPolicy === undefined
      ? savedOrNull(data.default_policy)
      : unsaved.defaultPolicy;

  /** Queues a save of `edit`. The edited values show at once; a failed save
   * puts the saved values back. Resolves when the save ends. */
  function save(edit: IntegrationActionsUpdate): Promise<void> {
    const edits = Object.entries(edit.actions).map(
      ([id, value]) => [Number(id), value] as const
    );
    setUnsaved((current) => ({
      defaultPolicy:
        edit.default_policy === undefined
          ? current.defaultPolicy
          : edit.default_policy,
      actions: new Map([...current.actions, ...edits]),
    }));
    const run = queue.current.then(async () => {
      const saved = latest.current;
      // Only the values that differ from the saved ones, so a save from a
      // stale page keeps the newer settings of the other rows.
      const update: IntegrationActionsUpdate = {
        actions: Object.fromEntries(
          edits.filter(
            ([id, value]) =>
              value !==
              savedOrNull(
                saved?.actions.find((action) => action.id === id)
                  ?.admin_policy ?? null
              )
          )
        ),
      };
      if (
        edit.default_policy !== undefined &&
        edit.default_policy !== savedOrNull(saved?.default_policy ?? null)
      )
        update.default_policy = edit.default_policy;
      try {
        if (
          update.default_policy !== undefined ||
          Object.keys(update.actions).length > 0
        ) {
          const result: IntegrationActionsResponse =
            await updateIntegrationActions(integration.id, update);
          latest.current = result;
          await mutate(result, { revalidate: false });
        }
      } catch (saveError) {
        toast.error(fetchErrorDetail(saveError) ?? t("saveFailed"));
      } finally {
        // A newer change of the same value stays until its own save ends.
        setUnsaved((current) => ({
          defaultPolicy:
            edit.default_policy !== undefined &&
            current.defaultPolicy === edit.default_policy
              ? undefined
              : current.defaultPolicy,
          actions: new Map(
            [...current.actions].filter(
              ([id, value]) =>
                !edits.some(
                  ([editId, edited]) => editId === id && edited === value
                )
            )
          ),
        }));
      }
    });
    queue.current = run;
    return run;
  }

  function applied(
    action: IntegrationActionView,
    value: EffectivePolicy
  ): EffectivePolicy {
    return action.always_asks && value === "allow" ? "ask" : value;
  }

  /** The value the action runs with: its own, else the default. */
  function effective(action: IntegrationActionView): EffectivePolicy {
    const own = unsaved.actions.has(action.id)
      ? (unsaved.actions.get(action.id) ?? null)
      : savedOrNull(action.admin_policy);
    return applied(action, own ?? defaultPolicy ?? action.default_policy);
  }

  async function saveAlwaysAllow(allow: boolean) {
    setSavingAlwaysAllow(allow);
    try {
      await updateIntegration(integration.id, {
        users_can_save_always_allow: allow,
      });
    } catch (saveError) {
      toast.error(fetchErrorDetail(saveError) ?? t("alwaysAllow.saveFailed"));
      setSavingAlwaysAllow(null);
      return;
    }
    // The switch keeps the saved value until the integration loads again.
    await refreshIntegration();
    setSavingAlwaysAllow(null);
  }

  function refresh() {
    setRefreshing(true);
    // In the save queue, so an older listing never lands over a newer save.
    const run = queue.current.then(async () => {
      try {
        const next = await refreshIntegrationActions(integration.id);
        latest.current = next;
        await mutate(next, { revalidate: false });
        toast.success(
          t("refreshed", {
            count: next.actions.filter((action) => action.available).length,
          })
        );
      } catch (refreshError) {
        toast.error(fetchErrorDetail(refreshError) ?? t("refreshFailed"));
      } finally {
        setRefreshing(false);
      }
    });
    queue.current = run;
    return run;
  }

  // An unavailable action is hidden; a save leaves its setting as it is.
  const listed = data.actions.filter((action) => action.available);
  const productNames = new Map<number, string>(
    integration.config.shape === "mcp_server"
      ? integration.config.products.flatMap((product) =>
          product.mcp_server_id == null
            ? []
            : [[product.mcp_server_id, product.name] as const]
        )
      : []
  );
  const selectedActions = listed.filter((action) =>
    selected.has(String(action.id))
  );

  async function setSelectedPolicy(value: PolicyValue | null) {
    setBulkBusy(true);
    await save({
      actions: Object.fromEntries(
        selectedActions
          // An action that always asks takes no Allow.
          .filter((action) => !(value === "allow" && action.always_asks))
          .map((action) => [action.id, value])
      ),
    });
    setBulkBusy(false);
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
  const showRefresh = isMcp && !(waitingForConnection && individual);

  const refreshButton = showRefresh && (
    <Button
      key="refresh"
      prominence="tertiary"
      icon={refreshing ? IconLoader : SvgRefreshCw}
      disabled={refreshing || readOnly}
      tooltip={t("refresh")}
      aria-label={t("refresh")}
      onClick={() => void refresh()}
    />
  );

  const columns: TableColumn<ActionRow<IntegrationActionView>>[] = [
    {
      kind: "display",
      id: "permission",
      title: t("columns.permission"),
      width: { weight: 40, minWidth: isMobile ? 120 : 280 },
      alignment: "right",
      cell: (row) => (
        <Section
          flexDirection="row"
          justifyContent="end"
          alignItems="center"
          gap={1}
          height="auto"
        >
          {row.action.can_test && !readOnly && (
            <Button
              size="sm"
              prominence="tertiary"
              disabled={connectionTest.running !== null}
              aria-label={detailCopy("testActionLabel", { action: row.name })}
              onClick={() => void connectionTest.run(row.action.id)}
            >
              {detailCopy("testRun")}
            </Button>
          )}
          <PolicyToggle
            label={row.name}
            showLabels={!isMobile}
            // Only this row waits for its save.
            disabled={readOnly || unsaved.actions.has(row.action.id)}
            disabledValues={row.action.always_asks ? ["allow"] : undefined}
            value={effective(row.action)}
            onChange={(value) =>
              void save({ actions: { [row.action.id]: value } })
            }
          />
        </Section>
      ),
    },
  ];

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      <DetailSection title={t("settings")}>
        <ContentAction
          font="main-ui-action"
          title={t("default.title")}
          description={
            defaultPolicy === null
              ? t("default.unset")
              : t("default.description")
          }
          padding={0}
          rightChildren={
            <Section flexDirection="row" width="auto" height="auto" gap={1}>
              {defaultPolicy !== null && (
                <Button
                  size="xs"
                  prominence="tertiary"
                  disabled={readOnly || unsaved.defaultPolicy !== undefined}
                  onClick={() =>
                    void save({ default_policy: null, actions: {} })
                  }
                >
                  {t("default.clear")}
                </Button>
              )}
              <PolicyToggle
                label={t("default.title")}
                showLabels={!isMobile}
                disabled={readOnly || unsaved.defaultPolicy !== undefined}
                value={defaultPolicy}
                onChange={(value) =>
                  void save({ default_policy: value, actions: {} })
                }
              />
            </Section>
          }
        />
        <InputHorizontal
          withLabel
          title={t("alwaysAllow.title")}
          description={t("alwaysAllow.description")}
          disabled={readOnly}
        >
          <InputSwitch
            aria-label={t("alwaysAllow.title")}
            checked={
              savingAlwaysAllow ?? integration.users_can_save_always_allow
            }
            disabled={readOnly}
            loading={savingAlwaysAllow !== null}
            onCheckedChange={(allow) => {
              if (savingAlwaysAllow === null) void saveAlwaysAllow(allow);
            }}
          />
        </InputHorizontal>
      </DetailSection>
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
              <Section flexDirection="row" width="auto" height="auto" gap={1}>
                {refreshButton}
                <Button
                  prominence="secondary"
                  onClick={() => onOpenConfiguration("signIn")}
                >
                  {t("connectFirst.open")}
                </Button>
              </Section>
            }
          />
        )
      ) : listed.length === 0 ? (
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          height="auto"
        >
          <Text font="secondary-body" color="text-03">
            {t("empty")}
          </Text>
          {refreshButton}
        </Section>
      ) : (
        <IntegrationActionsTable
          actions={listed}
          productNames={productNames}
          columns={columns}
          selection={
            readOnly ? undefined : { values: selected, onChange: setSelected }
          }
          headerActions={() => (
            <Section flexDirection="row" width="auto" height="auto" gap={1}>
              {selectedActions.length > 0 && (
                <>
                  <Section width={11} height="auto">
                    <InputSingleSelect
                      aria-label={t("bulk.set", {
                        count: selectedActions.length,
                      })}
                      placeholder={t("bulk.placeholder")}
                      value=""
                      disabled={bulkBusy}
                      options={[
                        ...policyOptions.map((option) => ({
                          value: option.value,
                          title: option.label,
                          disabled:
                            option.value === "allow" &&
                            selectedActions.every(
                              (action) => action.always_asks
                            ),
                        })),
                        {
                          options: [
                            { value: USE_DEFAULTS, title: t("useDefaults") },
                          ],
                        },
                      ]}
                      onValueChange={(picked) => {
                        if (picked === USE_DEFAULTS)
                          void setSelectedPolicy(null);
                        const option = policyOptions.find(
                          (candidate) => candidate.value === picked
                        );
                        if (option) void setSelectedPolicy(option.value);
                      }}
                    />
                  </Section>
                  <Button
                    prominence="tertiary"
                    disabled={bulkBusy}
                    onClick={() => setSelected(new Set())}
                  >
                    {t("bulk.clear")}
                  </Button>
                </>
              )}
              {refreshButton}
            </Section>
          )}
        />
      )}
    </Section>
  );
}

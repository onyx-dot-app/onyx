"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  InputSingleSelect,
  InputSwitch,
  MessageCard,
  Text,
  type TableCellValue,
  type TableColumn,
} from "@opal/components";
import {
  Content,
  ContentAction,
  InputHorizontal,
  Section,
  toast,
} from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlus, SvgRefreshCw } from "@opal/icons";
import { useScreenSize } from "@opal/hooks";
import PolicyToggle, {
  usePolicyOptions,
} from "@/sections/actions/PolicyToggle";
import AdminTable from "@/sections/customize/AdminTable";
import IntegrationSection from "@/sections/integrations/IntegrationSection";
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

const withoutPeriod = (text: string) => text.replace(/\.$/, "");

/** The bulk choice that clears the admin values of the selected actions. */
const USE_DEFAULTS = "defaults";

interface ActionRow {
  action: IntegrationActionView;
  name: string;
  /** Empty when it only repeats the name. */
  description: string;
}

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
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [refreshing, setRefreshing] = useState(false);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [unsaved, setUnsaved] = useState<Unsaved>({ actions: new Map() });
  // Saves run one at a time in the order of the changes, so an older value
  // never lands after a newer one. Each compares with the latest saved
  // values when it runs.
  const queue = useRef<Promise<void>>(Promise.resolve());
  const latest = useRef(data);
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
  const rows: ActionRow[] = listed.map((action) => {
    const product =
      action.mcp_server_id == null
        ? undefined
        : productNames.get(action.mcp_server_id);
    return {
      action,
      name:
        product && (nameCounts.get(action.display_name) ?? 0) > 1
          ? `${action.display_name} (${product})`
          : action.display_name,
      description:
        action.description &&
        withoutPeriod(action.description) !== withoutPeriod(action.display_name)
          ? action.description
          : "",
    };
  });
  const selectedRows = rows.filter((row) =>
    selected.has(String(row.action.id))
  );

  async function setSelectedPolicy(value: PolicyValue | null) {
    setBulkBusy(true);
    await save({
      actions: Object.fromEntries(
        selectedRows
          // An action that always asks takes no Allow.
          .filter((row) => !(value === "allow" && row.action.always_asks))
          .map((row) => [row.action.id, value])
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

  const qualifier: TableColumn<ActionRow>[] = readOnly
    ? []
    : [
        {
          kind: "qualifier",
          selectLabel: (row) => t("select", { name: row.name }),
        },
      ];
  const columns: TableColumn<ActionRow>[] = [
    ...qualifier,
    {
      kind: "data",
      id: "action",
      title: t("columns.action"),
      value: (row) => `${row.name} ${row.description}`,
      weight: 60,
      sortable: false,
      cell: (_value: TableCellValue, row: ActionRow) => (
        <Content
          title={row.name}
          description={
            row.action.always_asks
              ? t("alwaysAsks")
              : row.description || undefined
          }
          descriptionMaxLines={1}
          descriptionOverflowTooltip
          badge={
            row.action.read_only === true
              ? { title: t("badge.readOnly") }
              : row.action.read_only === false
                ? { title: t("badge.write") }
                : undefined
          }
        />
      ),
    },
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
      <IntegrationSection title={t("settings")}>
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
      </IntegrationSection>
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
        <AdminTable
          label={t("title")}
          items={rows}
          columns={columns}
          getRowId={(row) => String(row.action.id)}
          selectionBehavior={readOnly ? "no-select" : "multi-select"}
          values={selected}
          onSelectionChange={setSelected}
          query={query}
          search={{
            value: query,
            onChange: setQuery,
            placeholder: t("search", { count: listed.length }),
          }}
          actions={
            <Section flexDirection="row" width="auto" height="auto" gap={1}>
              {selectedRows.length > 0 && (
                <>
                  <Section width={11} height="auto">
                    <InputSingleSelect
                      aria-label={t("bulk.set", {
                        count: selectedRows.length,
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
                            selectedRows.every((row) => row.action.always_asks),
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
          }
        />
      )}
    </Section>
  );
}

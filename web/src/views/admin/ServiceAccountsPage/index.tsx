"use client";

import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { useSettings } from "@/lib/settings/hooks";
import useSWR, { mutate } from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { SettingsLayouts, toast, Section } from "@opal/layouts";
import {
  BasicModalFooter,
  Button,
  Code,
  CopyButton,
  Dropdown,
  MessageCard,
  Modal,
  Table,
  Badge,
  Text,
  useCreateModal,
  type TableColumn,
} from "@opal/components";
import { Content } from "@opal/layouts";
import {
  SvgDownload,
  SvgKey,
  SvgMoreHorizontal,
  SvgRefreshCw,
  SvgTrash,
  SvgUserEdit,
  SvgUserKey,
  SvgUsers,
} from "@opal/icons";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import AdminListHeader from "@/sections/admin/AdminListHeader";
import { ConfirmationModalLayout } from "@opal/layouts";
import { escapeMarkdown, markdown } from "@opal/utils";

import { useBillingInformation } from "@/hooks/useBillingInformation";
import { BillingStatus, hasActiveSubscription } from "@/lib/billing/types";
import {
  deleteApiKey,
  regenerateApiKey,
  updateApiKey,
} from "@/views/admin/ServiceAccountsPage/svc";
import type { ApiKeyDescriptor } from "@onyx-ai/shared/api";
import ApiKeyFormModal from "@/views/admin/ServiceAccountsPage/ApiKeyFormModal";
import EditServiceAccountModal from "@/views/admin/ServiceAccountsPage/EditServiceAccountModal";

const API_KEY_SWR_KEY = SWR_KEYS.adminApiKeys;
const DISCORD_SERVICE_API_KEY_NAME = "discord-bot-service";
const route = ADMIN_ROUTES.API_KEYS;

export default function ServiceAccountsPage() {
  const t = useTranslations("admin.serviceAccounts");
  const { appName } = useSettings();
  const adminRouteTitle = useAdminRouteTitle();
  const {
    data: apiKeys,
    isLoading,
    error,
  } = useSWR<ApiKeyDescriptor[]>(API_KEY_SWR_KEY, errorHandlingFetcher);

  const { data: billingData } = useBillingInformation();
  const isTrialing =
    billingData !== undefined &&
    hasActiveSubscription(billingData) &&
    billingData.status === BillingStatus.TRIALING;

  const [fullApiKey, setFullApiKey] = useState<string | null>(null);
  const formModal = useCreateModal();
  const [selectedApiKey, setSelectedApiKey] = useState<
    ApiKeyDescriptor | undefined
  >();
  const [search, setSearch] = useState("");
  const [regenerateTarget, setRegenerateTarget] =
    useState<ApiKeyDescriptor | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ApiKeyDescriptor | null>(
    null
  );
  const [groupsRolesTarget, setGroupsRolesTarget] =
    useState<ApiKeyDescriptor | null>(null);
  // Targets stay set on close so each modal stays mounted while it animates out.
  const regenerateModal = useCreateModal();
  const deleteModal = useCreateModal();
  const groupsRolesModal = useCreateModal();

  const visibleApiKeys = (apiKeys ?? []).filter(
    (key) => key.api_key_name !== DISCORD_SERVICE_API_KEY_NAME
  );

  const filteredApiKeys = visibleApiKeys.filter(
    (key) =>
      !search ||
      (key.api_key_name ?? "").toLowerCase().includes(search.toLowerCase()) ||
      key.api_key_display.toLowerCase().includes(search.toLowerCase())
  );

  const handleRegenerate = async (apiKey: ApiKeyDescriptor) => {
    try {
      const response = await regenerateApiKey(apiKey);
      if (!response.ok) {
        const errorMsg = await response.text();
        toast.error(
          t("toasts.regenerateFailedWithDetail", { detail: errorMsg })
        );
        return;
      }
      const newKey: ApiKeyDescriptor = await response.json();
      setFullApiKey(newKey.api_key ?? null);
      mutate(API_KEY_SWR_KEY);
    } catch (e) {
      toast.error(
        e instanceof Error ? e.message : t("toasts.regenerateFailed")
      );
    }
  };

  const handleDelete = async (apiKey: ApiKeyDescriptor) => {
    try {
      const response = await deleteApiKey(apiKey.api_key_id);
      if (!response.ok) {
        const errorMsg = await response.text();
        toast.error(t("toasts.deleteFailedWithDetail", { detail: errorMsg }));
        return;
      }
      mutate(API_KEY_SWR_KEY);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : t("toasts.deleteFailed"));
    }
  };

  const columns = useMemo(
    (): TableColumn<ApiKeyDescriptor>[] => [
      {
        kind: "qualifier",
        content: "icon",
        icon: () => SvgUserKey,
      },
      {
        kind: "data",
        field: "api_key_name",
        title: t("table.columns.name.header"),
        weight: 25,
        cell: (value, row) => (
          <Content
            font="main-ui-body"
            title={value || t("table.name.unnamed")}
            badge={
              row.restrict_personas
                ? {
                    title: t("table.name.restrictedBadge.label"),
                    tooltip: t("table.name.restrictedBadge.tooltip"),
                  }
                : undefined
            }
          />
        ),
      },
      {
        kind: "data",
        field: "api_key_display",
        title: t("table.columns.apiKey.header"),
        weight: 30,
        cell: (value) => (
          <Text font="secondary-mono" color="text-03">
            {value}
          </Text>
        ),
      },
      {
        kind: "display",
        id: "groups",
        title: t("table.columns.groups.header"),
        width: { weight: 25, minWidth: 160 },
        cell: (row) => {
          const groups = row.groups ?? [];
          if (groups.length === 0) {
            return (
              <Text font="secondary-body" color="text-03">
                —
              </Text>
            );
          }
          const maxVisible = 2;
          const visible = groups.slice(0, maxVisible);
          const overflow = groups.length - maxVisible;
          return (
            <div className="flex items-center gap-1 overflow-hidden flex-nowrap min-w-0">
              {visible.map((g) => (
                <Badge key={g.id} title={g.name} size={6} />
              ))}
              {overflow > 0 && (
                <Badge
                  title={t("table.groups.overflow.label", { count: overflow })}
                  size={6}
                />
              )}
            </div>
          );
        },
      },
      {
        kind: "actions",
        cell: (row) => (
          <div className="flex flex-row gap-1">
            <Button
              icon={SvgRefreshCw}
              prominence="tertiary"
              tooltip={t("table.regenerateButton.tooltip")}
              onClick={() => {
                setRegenerateTarget(row);
                regenerateModal.toggle(true);
              }}
            />
            <Dropdown>
              <Dropdown.Trigger asChild>
                <Button
                  icon={SvgMoreHorizontal}
                  prominence="tertiary"
                  tooltip={t("table.moreButton.tooltip")}
                  aria-label={t("table.moreButton.tooltip")}
                />
              </Dropdown.Trigger>
              <Dropdown.Data
                label={t("table.moreButton.tooltip")}
                items={[
                  {
                    kind: "action",
                    id: "groups",
                    icon: SvgUsers,
                    title: t("table.actions.groups.label"),
                    onSelect: () => {
                      setGroupsRolesTarget(row);
                      groupsRolesModal.toggle(true);
                    },
                  },
                  {
                    kind: "action",
                    id: "edit",
                    icon: SvgUserEdit,
                    title: t("table.actions.edit.label"),
                    onSelect: () => {
                      setSelectedApiKey(row);
                      formModal.toggle(true);
                    },
                  },
                  {
                    kind: "action",
                    id: "delete",
                    icon: SvgTrash,
                    danger: true,
                    title: t("table.actions.delete.label"),
                    onSelect: () => {
                      setDeleteTarget(row);
                      deleteModal.toggle(true);
                    },
                  },
                ]}
              />
            </Dropdown>
          </div>
        ),
      },
    ],
    [t]
  );

  const hasKeys = visibleApiKeys.length > 0;

  return (
    <SettingsLayouts.Root
      loading={isLoading}
      error={error ? t("page.error.description") : false}
    >
      <SettingsLayouts.Header
        title={adminRouteTitle(route)}
        icon={route.icon}
        description={t("page.description", { appName })}
        divider
      />

      <SettingsLayouts.Body>
        {isTrialing && (
          <MessageCard
            variant="warning"
            title={t("trialNotice.title")}
            description={t("trialNotice.description")}
          />
        )}

        <div className="flex flex-col">
          <AdminListHeader
            hasItems={hasKeys}
            searchQuery={search}
            onSearchQueryChange={setSearch}
            placeholder={t("list.search.placeholder")}
            emptyStateText={t("list.empty.description")}
            onAction={() => {
              setSelectedApiKey(undefined);
              formModal.toggle(true);
            }}
            actionLabel={t("list.createButton.label")}
          />

          {hasKeys && (
            <Table
              items={filteredApiKeys}
              getRowId={(row) => String(row.api_key_id)}
              columns={columns}
              query={search}
            />
          )}
        </div>
      </SettingsLayouts.Body>

      <Modal open={!!fullApiKey}>
        <Modal.Content width="sm" height="sm">
          <Modal.Header
            title={t("keyModal.title")}
            icon={SvgKey}
            onClose={() => setFullApiKey(null)}
            description={t("keyModal.description")}
          />
          <Modal.Body>
            <Code showCopyButton={false}>{fullApiKey ?? ""}</Code>
          </Modal.Body>
          <Modal.Footer>
            <BasicModalFooter
              left={
                <Button
                  prominence="secondary"
                  icon={SvgDownload}
                  onClick={() => {
                    if (!fullApiKey) return;
                    const blob = new Blob([fullApiKey], {
                      type: "text/plain",
                    });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement("a");
                    a.href = url;
                    a.download = "onyx-api-key.txt";
                    a.click();
                    URL.revokeObjectURL(url);
                  }}
                >
                  {t("keyModal.downloadButton.label")}
                </Button>
              }
              submit={
                <CopyButton
                  prominence="primary"
                  getCopyText={() => fullApiKey ?? ""}
                >
                  {t("keyModal.copyButton.label")}
                </CopyButton>
              }
            />
          </Modal.Footer>
        </Modal.Content>
      </Modal>

      <formModal.Provider>
        <ApiKeyFormModal
          onCreateApiKey={(apiKey) => {
            setFullApiKey(apiKey.api_key ?? null);
          }}
          onClose={() => {
            // `selectedApiKey` stays set until the next open, so the modal
            // keeps its edit/create mode while it animates out.
            formModal.toggle(false);
            mutate(API_KEY_SWR_KEY);
          }}
          apiKey={selectedApiKey}
        />
      </formModal.Provider>

      <groupsRolesModal.Provider>
        {groupsRolesTarget && (
          <EditServiceAccountModal
            apiKey={groupsRolesTarget}
            onClose={() => groupsRolesModal.toggle(false)}
            onMutate={() => mutate(API_KEY_SWR_KEY)}
          />
        )}
      </groupsRolesModal.Provider>

      <regenerateModal.Provider>
        {regenerateTarget && (
          <ConfirmationModalLayout
            icon={SvgRefreshCw}
            title={t("regenerateModal.title")}
            onClose={() => regenerateModal.toggle(false)}
            submit={
              <Button
                variant="danger"
                onClick={async () => {
                  regenerateModal.toggle(false);
                  await handleRegenerate(regenerateTarget);
                }}
              >
                {t("regenerateModal.submit.label")}
              </Button>
            }
          >
            <Text as="p" color="text-03">
              {markdown(
                t("regenerateModal.description", {
                  name:
                    regenerateTarget.api_key_name || t("table.name.unnamed"),
                  keyDisplay: regenerateTarget.api_key_display,
                })
              )}
            </Text>
          </ConfirmationModalLayout>
        )}
      </regenerateModal.Provider>

      <deleteModal.Provider>
        {deleteTarget && (
          <ConfirmationModalLayout
            icon={SvgTrash}
            title={t("deleteModal.title")}
            onClose={() => deleteModal.toggle(false)}
            submit={
              <Button
                variant="danger"
                onClick={async () => {
                  await handleDelete(deleteTarget);
                  deleteModal.toggle(false);
                }}
              >
                {t("deleteModal.submit.label")}
              </Button>
            }
          >
            <Section alignItems="start" gap={2}>
              <Text as="p" color="text-03">
                {markdown(
                  t("deleteModal.description", {
                    name: escapeMarkdown(
                      deleteTarget.api_key_name || t("table.name.unnamed")
                    ),
                    keyDisplay: deleteTarget.api_key_display,
                    appName: escapeMarkdown(appName),
                  })
                )}
              </Text>
              <Text as="p" color="text-03">
                {t("deleteModal.warning")}
              </Text>
            </Section>
          </ConfirmationModalLayout>
        )}
      </deleteModal.Provider>
    </SettingsLayouts.Root>
  );
}

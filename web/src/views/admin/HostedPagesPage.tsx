"use client";

import { useState, type ReactNode } from "react";
import { useFormatter, useLocale, useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import type { AdminHostedPage } from "@onyx-ai/shared/api";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import {
  Button,
  Card,
  Dropdown,
  InputSingleComboBox,
  InputSingleSelect,
  InputSwitch,
  MessageCard,
  OnyxLoader,
  Table,
  Tag,
  Text,
  useCreateModal,
  type TableColumn,
} from "@opal/components";
import {
  SvgMinusCircle,
  SvgTrash,
  SvgUser,
  SvgUserSync,
  SvgUsers,
} from "@opal/icons";
import SvgNoResult from "@opal/illustrations/no-result";
import {
  ConfirmationModalLayout,
  Content,
  IllustrationContent,
  InputHorizontal,
  Section,
  SettingsLayouts,
  toast,
} from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { timeAgo } from "@opal/time";
import { richNodes } from "@opal/utils";
import useShareableUsers from "@/hooks/useShareableUsers";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import { fetchErrorDetail } from "@/lib/fetcher";
import {
  deleteHostedPageAsAdmin,
  fetchHostedPagesAsAdmin,
  handOverHostedPageAsAdmin,
  hostedPagePath,
  hostedPageShareKey,
  hostedPageShareName,
  removeHostedPageShareAsAdmin,
  type HostedPageShare,
} from "@/lib/hostedPages/svc";
import { useSettings } from "@/lib/settings/hooks";
import { updateAdminSettings } from "@/lib/settings/svc";
import type { Settings } from "@/lib/settings/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import AdminListHeader from "@/sections/admin/AdminListHeader";

const PAGE_SIZE = 10;
const route = ADMIN_ROUTES.ARTIFACTS;
const RETENTION_PRESET_DAYS = [30, 60, 90, 180, 365];
const RETENTION_DEFAULT_DAYS = 90;

/** The workspace's settings for hosted pages. Each control saves only its
 * own field. */
function HostedPageSettings() {
  const t = useTranslations("admin.chatPreferences");
  const tInputSelect = useTranslations("common.inputSelect");
  const navigation = useNavigation();
  const { mutate } = useSWRConfig();
  const settings = useSettings();
  const enabled = settings.hosted_pages_enabled ?? false;
  const retentionDays =
    settings.hosted_page_retention_days ?? RETENTION_DEFAULT_DAYS;
  // A period that the API saved outside the presets shows as its own option.
  const retentionOptions = [
    ...new Set([...RETENTION_PRESET_DAYS, retentionDays]),
  ]
    .sort((a, b) => a - b)
    .map((days) => ({
      value: String(days),
      title: t("hostedPages.retention.days", { days }),
    }));

  async function save(updates: Partial<Settings>) {
    try {
      await updateAdminSettings(updates);
      navigation.refresh();
      await mutate(SWR_KEYS.settings);
    } catch {
      toast.error(t("toasts.settingsUpdateFailed"));
    }
  }

  return (
    <Card border="solid" rounding={4}>
      <Section alignItems="stretch">
        <InputHorizontal
          title={t("hostedPages.title")}
          description={t("hostedPages.description")}
          withLabel
        >
          <InputSwitch
            checked={enabled}
            onCheckedChange={(checked) => {
              void save({ hosted_pages_enabled: checked });
            }}
          />
        </InputHorizontal>
        {enabled && (
          <InputHorizontal
            title={t("hostedPages.retention.title")}
            description={t("hostedPages.retention.description")}
            withLabel
            responsive
          >
            <div className="w-full sm:w-60">
              <InputSingleSelect
                aria-label={t("hostedPages.retention.title")}
                value={String(retentionDays)}
                // A page always has a period, so a second pick of the
                // saved one clears nothing.
                defaultOption={String(RETENTION_DEFAULT_DAYS)}
                onValueChange={(value) => {
                  void save({ hosted_page_retention_days: Number(value) });
                }}
                placeholder={tInputSelect("placeholder.fallback")}
                options={retentionOptions}
              />
            </div>
          </InputHorizontal>
        )}
        {enabled && (
          <InputHorizontal
            title={t("hostedPages.dataRequests.title")}
            description={t("hostedPages.dataRequests.description")}
            withLabel
          >
            <InputSwitch
              checked={settings.hosted_page_data_requests_enabled ?? true}
              onCheckedChange={(checked) => {
                void save({ hosted_page_data_requests_enabled: checked });
              }}
            />
          </InputHorizontal>
        )}
      </Section>
    </Card>
  );
}

/** Renders a name inside the confirmation sentence with emphasis. */
function nameTag(chunks: ReactNode) {
  return (
    <Text as="span" color="text-05">
      {richNodes(chunks)}
    </Text>
  );
}

interface SharedPage {
  page: AdminHostedPage;
  share: HostedPageShare;
}

interface PageSharesProps {
  page: AdminHostedPage;
  onRemove: (share: HostedPageShare) => void;
}

/** Who a page is shared with: the first name and how many more. Each tag
 * opens the list of every share, and a pick asks to remove that one. A group
 * shows by its name, never by its members. */
function PageShares({ page, onRemove }: PageSharesProps) {
  const t = useTranslations("admin.hostedPages");
  const shares: HostedPageShare[] = [
    ...page.shares.users,
    ...page.shares.groups,
  ];
  const [first] = shares;
  if (!first)
    return (
      <Text as="span" font="secondary-body" color="text-03">
        {t("table.notShared")}
      </Text>
    );
  const shareIcon = (share: HostedPageShare) =>
    "user_id" in share ? SvgUser : SvgUsers;
  return (
    <Dropdown>
      <Section flexDirection="row" justifyContent="start" gap={1} height="fit">
        <Dropdown.Trigger asChild>
          <Tag
            icon={shareIcon(first)}
            title={hostedPageShareName(first)}
            truncate
            onClick={() => undefined}
          />
        </Dropdown.Trigger>
        {/* Its own tag, so a long first name cannot cut the count off. */}
        {shares.length > 1 && (
          <Dropdown.Trigger asChild>
            <Tag
              title={t("table.shares.more", { count: shares.length - 1 })}
              onClick={() => undefined}
            />
          </Dropdown.Trigger>
        )}
      </Section>
      <Dropdown.Data
        label={t("table.shares.menu.label", {
          name: publishedFileLabel(page),
        })}
        items={[
          {
            kind: "group",
            title: t("table.shares.menu.title"),
            items: shares.map((share) => ({
              kind: "action" as const,
              id: hostedPageShareKey(share),
              icon: shareIcon(share),
              title: hostedPageShareName(share),
              onSelect: () => onRemove(share),
            })),
          },
        ]}
      />
    </Dropdown>
  );
}

interface HandOverModalProps {
  page: AdminHostedPage;
  onClose: () => void;
  /** Hands the page to the user of this id and email. */
  onHandOver: (userId: string, email: string) => Promise<void>;
}

/** Asks an admin for the new owner of a page, and says what a hand-over
 * does before the admin confirms it. */
function HandOverModal({ page, onClose, onHandOver }: HandOverModalProps) {
  const t = useTranslations("admin.hostedPages.handOverModal");
  const { data: users, error } = useShareableUsers({ includeApiKeys: false });
  const [typed, setTyped] = useState("");
  const [userId, setUserId] = useState<string | null>(null);
  const [handingOver, setHandingOver] = useState(false);
  const options = (users ?? []).map((user) => {
    const owns = user.email === page.owner_email;
    return {
      value: user.id,
      title: user.email,
      icon: SvgUser,
      description: owns ? t("newOwner.currentOwner") : undefined,
      disabled: owns,
    };
  });
  const picked = options.find((option) => option.value === userId);
  return (
    <ConfirmationModalLayout
      icon={SvgUserSync}
      title={t("title")}
      onClose={handingOver ? undefined : onClose}
      submit={
        <Button
          disabled={!picked || handingOver}
          onClick={async () => {
            if (!picked) return;
            setHandingOver(true);
            await onHandOver(picked.value, picked.title);
          }}
        >
          {t("submit.label")}
        </Button>
      }
    >
      <Text as="p" color="text-03">
        {richNodes(
          t.rich("description", {
            name: publishedFileLabel(page),
            owner: page.owner_email,
            strong: nameTag,
          })
        )}
      </Text>
      <InputSingleComboBox
        aria-label={t("newOwner.label")}
        placeholder={t("newOwner.placeholder")}
        options={options}
        value={typed}
        // Typed text is no pick: the admin confirms a user of the list.
        onChange={(event) => {
          setTyped(event.target.value);
          setUserId(null);
        }}
        onValueChange={(value) => {
          setTyped(value);
          setUserId(value);
        }}
      />
      {!!error && (
        <MessageCard
          variant="error"
          role="alert"
          outerPadding={1}
          innerPadding={1}
          title={t("newOwner.loadError")}
          description={fetchErrorDetail(error) ?? undefined}
        />
      )}
    </ConfirmationModalLayout>
  );
}

/** The settings for hosted pages, and every hosted page of the workspace,
 * for an admin, who can open a page, remove a share of it, hand it to a new
 * owner and delete it. The list also shows while the setting is off. */
export default function HostedPagesPage() {
  const t = useTranslations("admin.hostedPages");
  const tList = useTranslations("admin.chatPreferences.hostedPages.manage");
  const navigation = useNavigation();
  const pagesOpen = useSettings().hosted_pages_enabled ?? false;
  const locale = useLocale();
  const format = useFormatter();
  const adminRouteTitle = useAdminRouteTitle();
  const {
    data: pages,
    error,
    isLoading,
    mutate,
  } = useSWR<AdminHostedPage[], Error>(
    SWR_KEYS.adminHostedPages,
    fetchHostedPagesAsAdmin
  );
  const [search, setSearch] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<AdminHostedPage | null>(
    null
  );
  const [shareTarget, setShareTarget] = useState<SharedPage | null>(null);
  const [handOverTarget, setHandOverTarget] = useState<AdminHostedPage | null>(
    null
  );
  const [removingShare, setRemovingShare] = useState(false);
  // A target stays set on close so its modal stays mounted while it
  // animates out.
  const deleteModal = useCreateModal();
  const shareModal = useCreateModal();
  const handOverModal = useCreateModal();
  const [handOverOpens, setHandOverOpens] = useState(0);

  const handleDelete = async (page: AdminHostedPage) => {
    try {
      await deleteHostedPageAsAdmin(page.artifact_id);
      toast.success(t("toasts.deleted", { name: publishedFileLabel(page) }));
    } catch (cause) {
      toast.error(fetchErrorDetail(cause) ?? t("toasts.deleteFailed"));
    }
    // Also after a failure: another admin can have deleted the page.
    await mutate();
  };

  const handleHandOver = async (
    page: AdminHostedPage,
    userId: string,
    email: string
  ) => {
    try {
      await handOverHostedPageAsAdmin(page.artifact_id, userId);
      toast.success(
        t("toasts.handedOver", { name: publishedFileLabel(page), owner: email })
      );
    } catch (cause) {
      toast.error(fetchErrorDetail(cause) ?? t("toasts.handOverFailed"));
    }
    handOverModal.toggle(false);
    // Also after a failure: another admin can have handed the page over.
    await mutate();
  };

  const handleRemoveShare = async ({ page, share }: SharedPage) => {
    try {
      await removeHostedPageShareAsAdmin(page.artifact_id, share);
      toast.success(t("toasts.shareRemoved"), {
        description: t("toasts.shareRemovedDetail", {
          name: publishedFileLabel(page),
          sharedWith: hostedPageShareName(share),
        }),
      });
    } catch (cause) {
      toast.error(fetchErrorDetail(cause) ?? t("toasts.shareRemoveFailed"));
    }
    // Also after a failure: the owner can have removed the share.
    await mutate();
  };

  const columns: TableColumn<AdminHostedPage>[] = [
    {
      kind: "data",
      id: "page",
      value: (row) => publishedFileLabel(row),
      title: t("table.columns.page.header"),
      weight: 24,
      truncate: true,
      cell: (_value: unknown, row: AdminHostedPage) => (
        <Content
          font="main-ui-action"
          title={publishedFileLabel(row)}
          titleMaxLines={1}
          description={
            row.title?.trim() ? stripBidiControls(row.name) : undefined
          }
          descriptionMaxLines={1}
        />
      ),
    },
    {
      kind: "data",
      field: "owner_email",
      title: t("table.columns.owner.header"),
      weight: 18,
      cell: (email) => (
        <Text as="span" font="secondary-body" color="text-03">
          {email}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "shares",
      title: t("table.columns.sharedWith.header"),
      width: { weight: 18, minWidth: 120 },
      truncate: true,
      cell: (row) => (
        <PageShares
          page={row}
          onRemove={(share) => {
            setShareTarget({ page: row, share });
            shareModal.toggle(true);
          }}
        />
      ),
    },
    {
      kind: "display",
      id: "reads",
      title: t("table.columns.reads.header"),
      width: { weight: 16, minWidth: 80 },
      truncate: true,
      cell: (row) => (
        <Text
          as="span"
          font="secondary-body"
          color="text-03"
          maxLines={1}
          overflowTooltip
        >
          {row.integrations.length > 0
            ? stripBidiControls(format.list(row.integrations))
            : t("table.readsNothing")}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "published_at",
      title: t("table.columns.published.header"),
      weight: 12,
      cell: (publishedAt) => (
        <Text as="span" font="secondary-body" color="text-03">
          {timeAgo(publishedAt, locale) ?? ""}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "last_opened_at",
      title: t("table.columns.lastOpened.header"),
      weight: 12,
      cell: (lastOpenedAt) => (
        <Text as="span" font="secondary-body" color="text-03">
          {timeAgo(lastOpenedAt, locale) ?? t("table.neverOpened")}
        </Text>
      ),
    },
    {
      kind: "actions",
      cell: (row) => (
        <Section flexDirection="row" gap={0.5} width="fit" height="fit">
          <Button
            icon={SvgUserSync}
            prominence="tertiary"
            tooltip={t("table.handOverButton.tooltip")}
            aria-label={t("table.handOverButton.label", {
              name: publishedFileLabel(row),
            })}
            onClick={() => {
              setHandOverTarget(row);
              setHandOverOpens((count) => count + 1);
              handOverModal.toggle(true);
            }}
          />
          <Button
            icon={SvgTrash}
            prominence="tertiary"
            tooltip={t("table.deleteButton.tooltip")}
            aria-label={t("table.deleteButton.label", {
              name: publishedFileLabel(row),
            })}
            onClick={() => {
              setDeleteTarget(row);
              deleteModal.toggle(true);
            }}
          />
        </Section>
      ),
    },
  ];

  const hasPages = (pages?.length ?? 0) > 0;
  // The table's own search also reads the date columns.
  const wanted = search.trim().toLowerCase();
  const shownPages = (pages ?? []).filter((row) =>
    [publishedFileLabel(row), row.name, row.owner_email].some((text) =>
      text.toLowerCase().includes(wanted)
    )
  );

  return (
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        title={adminRouteTitle(route)}
        icon={route.icon}
        description={t("page.description")}
        divider
      />

      <SettingsLayouts.Body>
        <HostedPageSettings />
        <Section gap={3} alignItems="stretch">
          <Content
            font="main-content-emphasis"
            title={tList("title")}
            description={tList("description")}
          />
          {/* In the list's place, so the settings stay in reach. */}
          {error ? (
            <MessageCard
              variant="error"
              role="alert"
              title={t("page.error.description")}
            />
          ) : isLoading ? (
            <Section height="fit" padding={6}>
              <OnyxLoader />
            </Section>
          ) : (
            <>
              <AdminListHeader
                hasItems={hasPages}
                searchQuery={search}
                onSearchQueryChange={setSearch}
                placeholder={t("list.search.placeholder")}
                emptyStateText={t("list.empty.description")}
              />
              {hasPages && (
                <Table
                  items={shownPages}
                  getRowId={(row) => row.artifact_id}
                  columns={columns}
                  pageSize={PAGE_SIZE}
                  onRowClick={(row) =>
                    navigation.go(hostedPagePath(row.artifact_id))
                  }
                  // The server opens no artifact while artifacts are off.
                  canClickRow={() => pagesOpen}
                  getRowLabel={(row) =>
                    t("table.openRow.label", { name: publishedFileLabel(row) })
                  }
                  emptyState={
                    <IllustrationContent
                      illustration={SvgNoResult}
                      title={t("table.noMatch.title")}
                      description={t("table.noMatch.description")}
                    />
                  }
                />
              )}
            </>
          )}
        </Section>
      </SettingsLayouts.Body>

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
                  deleteModal.toggle(false);
                  await handleDelete(deleteTarget);
                }}
              >
                {t("deleteModal.submit.label")}
              </Button>
            }
          >
            <Text as="p" color="text-03">
              {richNodes(
                t.rich("deleteModal.description", {
                  name: publishedFileLabel(deleteTarget),
                  owner: deleteTarget.owner_email,
                  strong: nameTag,
                })
              )}
            </Text>
          </ConfirmationModalLayout>
        )}
      </deleteModal.Provider>

      <handOverModal.Provider>
        {handOverTarget && (
          <HandOverModal
            // Each open starts with no pick.
            key={handOverOpens}
            page={handOverTarget}
            onClose={() => handOverModal.toggle(false)}
            onHandOver={(userId, email) =>
              handleHandOver(handOverTarget, userId, email)
            }
          />
        )}
      </handOverModal.Provider>

      <shareModal.Provider>
        {shareTarget && (
          <ConfirmationModalLayout
            icon={SvgMinusCircle}
            title={t("removeShareModal.title")}
            onClose={() => shareModal.toggle(false)}
            submit={
              <Button
                variant="danger"
                disabled={removingShare}
                onClick={async () => {
                  setRemovingShare(true);
                  shareModal.toggle(false);
                  await handleRemoveShare(shareTarget);
                  setRemovingShare(false);
                }}
              >
                {t("removeShareModal.submit.label")}
              </Button>
            }
          >
            <Text as="p" color="text-03">
              {richNodes(
                t.rich(
                  "user_id" in shareTarget.share
                    ? "removeShareModal.description.user"
                    : "removeShareModal.description.group",
                  {
                    name: publishedFileLabel(shareTarget.page),
                    owner: shareTarget.page.owner_email,
                    sharedWith: hostedPageShareName(shareTarget.share),
                    strong: nameTag,
                  }
                )
              )}
            </Text>
          </ConfirmationModalLayout>
        )}
      </shareModal.Provider>
    </SettingsLayouts.Root>
  );
}

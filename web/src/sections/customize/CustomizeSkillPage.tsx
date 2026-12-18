"use client";

import { useEffect, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import {
  Button,
  MessageCard,
  useCreateModal,
  type DropdownMenuItem,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgOrganization, SvgPackage } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import { useSkillManageLinks, useSkillName } from "@/lib/customize/hooks";
import { isInstalled } from "@/lib/customize/catalog";
import { skillChatHref } from "@/lib/chat/mentions";
import {
  adminSkillHref,
  customizeTabHref,
  pluginHref,
  pluginSkillHref,
  skillHref,
} from "@/lib/customize/paths";
import { placeItem } from "@/lib/customize/placement";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { refreshSkillLists } from "@/lib/skills/cache";
import {
  useChatSkills,
  usePluginDelete,
  usePluginEnablement,
  useSkillStatusBadge,
} from "@/lib/skills/hooks";
import {
  awaitsReview,
  canChangeOrganizationAccess,
} from "@/lib/skills/sharing";
import type {
  SkillEditableDetail,
  SkillPreview,
  SkillVersion,
  SkillVersionPreview,
} from "@/lib/skills/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import { useSkillAudience } from "@/sections/skills/useSkillAudience";
import CustomizePanel, {
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { ConfirmEntityModal } from "@/sections/modals/ConfirmEntityModal";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import { skillToggle } from "@/sections/customize/skillToggle";
import { skillInstallState } from "@/lib/customize/skills";
import { useListCrumb } from "@/sections/customize/useListCrumb";

const TABS = ["overview", "contents"] as const;

type SkillPageTab = (typeof TABS)[number];

/** `?tab=versions` opens Contents, which holds the versions. */
function parseTab(value: string | null): SkillPageTab {
  if (value === "versions") return "contents";
  return TABS.find((tab) => tab === value) ?? "overview";
}

interface CustomizeSkillPageProps {
  skillId: string;
  /** The panel whose skills list the page sits under. */
  from?: "customize" | "admin";
}

/** One skill: Overview and Contents, where an editor also picks, restores
 * and publishes versions. Edit opens the editor on the same route with
 * `?edit=1`. A built-in is read-only. */
export default function CustomizeSkillPage({
  skillId,
  from = "customize",
}: CustomizeSkillPageProps) {
  const t = useTranslations("customize.skillPage");
  const detailCopy = useTranslations("customize.detail");
  const headerCopy = useTranslations("customize.detail.header");
  const skillName = useSkillName();
  const skillsCrumb = useListCrumb("skills");
  const skillCopy = useTranslations("skills");
  const format = useFormatter();
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const { user } = useUser();
  const { mutate } = useSWRConfig();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_PLUGINS);
  const list = useUserSkills();
  const enablement = usePluginEnablement(list.refresh);
  const deletion = usePluginDelete({ noun: "skill" });
  const listed =
    list.data?.customs.find((item) => item.id === skillId) ??
    list.data?.builtins.find((item) => item.id === skillId);
  // An in-flight install or uninstall shows at once.
  const state =
    listed &&
    skillInstallState({ ...listed, enabled: enablement.enabledOf(listed) });
  const statusBadge = useSkillStatusBadge();
  // The skill's name in the chat's `/` menu, which can carry a prefix, so
  // the link reads it and never builds it.
  const chatSkills = useChatSkills({
    builtIns: true,
    enabled: from === "customize" && !!listed && listed.kind !== "plugin",
  });
  const chatName = listed
    ? chatSkills.entries.skills.find((entry) =>
        listed.source === "builtin"
          ? entry.builtInSkillId === listed.name
          : entry.pluginId === listed.id
      )?.name
    : undefined;
  // A skill that a manager sees but was not given is not on Customize. The
  // admin page manages it.
  const hidden = from === "customize" && listed?.member_visible === false;
  const isPlugin = listed?.kind === "plugin";
  const canEdit =
    !isPlugin &&
    (listed?.user_permission === "OWNER" ||
      listed?.user_permission === "EDITOR");
  const locked = listed?.content_locked === true;
  const canChangeContent = canEdit && !locked;
  const detail = useSWR<SkillEditableDetail>(
    canEdit ? SWR_KEYS.editablePlugin(skillId) : null,
    errorHandlingFetcher
  );
  const preview = useSWR<SkillPreview>(
    listed && !isPlugin && !canEdit ? SWR_KEYS.userSkillPreview(skillId) : null,
    errorHandlingFetcher
  );
  // A viewer gets the version they run and the earlier ones, read-only.
  const versions = useSWR<SkillVersion[]>(
    canEdit || (listed?.source === "custom" && !isPlugin)
      ? SWR_KEYS.pluginVersions(skillId)
      : null,
    errorHandlingFetcher
  );
  // A plugin, and a plugin's skill (`?skill=`), open under Plugins.
  const pluginSkillPath = searchParams.get("skill");
  useEffect(() => {
    if (!isPlugin) return;
    const base = pluginHref(skillId, undefined, from);
    navigation.go(
      pluginSkillPath ? pluginSkillHref(base, pluginSkillPath) : base,
      { replace: true }
    );
  }, [from, isPlugin, navigation, skillId, pluginSkillPath]);
  // The share dialog, as Share or as Move or Request for organization.
  const [sharing, setSharing] = useState<"share" | "organization" | null>(null);
  const [contentsDirty, setContentsDirty] = useState(false);
  const removeModal = useCreateModal();
  const manageLinks = useSkillManageLinks();
  const stateCopy = useTranslations("customize.catalog.state");
  const actionCopy = useTranslations("customize.catalog.placement.actions");

  const skill = detail.data ?? (canEdit ? undefined : listed);
  const audience = useSkillAudience();
  const instructions =
    detail.data?.instructions_markdown ?? preview.data?.instructions_markdown;
  const files = detail.data?.files ?? preview.data?.files ?? null;
  const editing = canChangeContent && searchParams.get("edit") === "1";
  const unsaved = useUnsavedChangesGuard({ isDirty: editing && contentsDirty });
  const tab = editing ? "contents" : parseTab(searchParams.get("tab"));
  const requestedVersionId = editing ? null : searchParams.get("version");
  // The version that shows when the URL names none: for an editor, the
  // current one, by the detail and not the separately cached list, so the
  // current contents never show under another version's URL; for a viewer,
  // the one they run.
  const runsVersionId =
    versions.data?.find((version) => version.user_runs)?.id ?? null;
  const baseVersionId = canEdit
    ? (detail.data?.current_version_id ?? null)
    : runsVersionId;
  // Another version shows in the Contents tab, read-only.
  const olderVersion =
    baseVersionId !== null
      ? versions.data?.find(
          (version) =>
            version.id === requestedVersionId && version.id !== baseVersionId
        )
      : undefined;
  const olderPreview = useSWR<SkillVersionPreview>(
    olderVersion ? SWR_KEYS.pluginVersion(skillId, olderVersion.id) : null,
    errorHandlingFetcher
  );
  // A requested version the list does not hold, or a list that failed:
  // never fall back to the current contents under a version URL.
  const versionMissing =
    requestedVersionId !== null &&
    !versions.isLoading &&
    !versions.data?.some((version) => version.id === requestedVersionId);
  // Read-only: an older version cannot be edited in place.
  const olderContents = olderVersion &&
    olderPreview.data && {
      description: olderPreview.data.description,
      versionNumber: olderVersion.version_number,
      instructions: olderPreview.data.instructions_markdown,
      files: olderPreview.data.files,
    };
  const shownFiles = olderVersion ? (olderContents?.files ?? null) : files;
  const listHref =
    from === "admin" ? "/admin/skills" : customizeTabHref("skills");
  const pageHref =
    from === "admin" ? adminSkillHref(skillId) : skillHref(skillId);
  /** Whether the newest detail loaded. SWR's revalidating `mutate` keeps
   * the cached detail when the request fails, so read it here instead. */
  async function refresh(): Promise<boolean> {
    const lists = refreshSkillLists(mutate);
    if (!canEdit) {
      await lists;
      return true;
    }
    try {
      const fresh = await errorHandlingFetcher<SkillEditableDetail>(
        SWR_KEYS.editablePlugin(skillId)
      );
      await Promise.all([
        detail.mutate(fresh, { revalidate: false }),
        versions.mutate(),
        lists,
      ]);
      return true;
    } catch {
      await lists;
      return false;
    }
  }

  function setEditing(next: boolean): void {
    navigation.go(next ? `${pageHref}?edit=1` : `${pageHref}?tab=contents`, {
      replace: true,
      scroll: false,
    });
  }

  function showVersion(versionId: string | null): void {
    navigation.go(
      versionId === null || versionId === baseVersionId
        ? `${pageHref}?tab=contents`
        : `${pageHref}?tab=contents&version=${versionId}`,
      { replace: true, scroll: false }
    );
  }

  async function remove(): Promise<void> {
    if (skill && (await deletion.remove(skill)))
      navigation.go(listHref, { replace: true });
  }

  // The header reads the cached list, so it shows once, complete.
  const updated = listed?.updated_at ? new Date(listed.updated_at) : null;
  // Where the skill comes from, as its row says it: an organization item
  // is the organization's, also for its owner.
  const placement = listed && placeItem({ kind: "skill", skill: listed });
  const links = listed && placement ? manageLinks(listed, placement) : null;
  const orgItem =
    placement?.source.kind === "organization" ||
    (placement?.source.kind === "marketplace" &&
      listed?.marketplace?.personal === false);
  const meta =
    listed && listed.source === "custom"
      ? t("meta", {
          owner:
            !listed.owner || orgItem
              ? t("ownerOrganization")
              : listed.owner.id === user?.id
                ? t("ownerYou")
                : t("ownerEmail", { email: listed.owner.email }),
          version: listed.current_version_number ?? 1,
          // The live version needs its own words only when it is not this one.
          published:
            listed.published_version_number === null ||
            listed.published_version_number === listed.current_version_number
              ? "none"
              : String(listed.published_version_number),
          updated: updated
            ? format.dateTime(updated, { month: "short", day: "numeric" })
            : "",
        })
      : undefined;

  // The "…" links, labeled by what the user can do on the page they open.
  const overflow: DropdownMenuItem[] = [
    ...(links?.moveLabel
      ? [
          {
            kind: "action" as const,
            id: "move",
            icon: SvgOrganization,
            title: links.moveLabel,
            onSelect: () => setSharing("organization"),
          },
        ]
      : []),
    ...(links?.marketplace
      ? [
          {
            kind: "action" as const,
            id: "marketplace",
            icon: SvgPackage,
            title: links.marketplace.label,
            onSelect: () =>
              links.marketplace && navigation.go(links.marketplace.href),
          },
        ]
      : []),
  ];

  const tabs: DetailTab<SkillPageTab>[] | null = skill
    ? [
        {
          value: "overview",
          label: t("tabs.overview"),
          // The description beside who gets the skill.
          content: (
            <DetailOverview
              description={{ text: skill.description }}
              facts={[...audience.facts(skill)]}
            />
          ),
        },
        {
          value: "contents",
          label: shownFiles
            ? t("tabs.contentsCount", { count: shownFiles.length + 1 })
            : t("tabs.contents"),
          marker:
            canEdit && detail.data && awaitsReview(detail.data)
              ? skillCopy("modals.share.pendingReview.title")
              : undefined,
          content:
            olderPreview.error || versionMissing ? (
              <Section alignItems="start" gap={2} height="auto">
                <MessageCard
                  variant="error"
                  title={skillCopy("modals.versions.preview.loadError.title")}
                />
                <Button
                  prominence="secondary"
                  onClick={() => {
                    void detail.mutate();
                    void versions.mutate();
                    void olderPreview.mutate();
                  }}
                >
                  {t("contents.retry")}
                </Button>
              </Section>
            ) : (requestedVersionId &&
                (versions.isLoading || (canEdit && !detail.data))) ||
              (olderVersion && !olderPreview.data) ? (
              <IconLoader />
            ) : !olderContents && preview.error ? (
              <Section alignItems="start" gap={2} height="auto">
                <MessageCard variant="error" title={t("contents.loadFailed")} />
                <Button
                  prominence="secondary"
                  onClick={() => void preview.mutate()}
                >
                  {t("contents.retry")}
                </Button>
              </Section>
            ) : !olderContents && !canEdit && preview.isLoading ? (
              <IconLoader />
            ) : (
              <SkillContentsTab
                name={skill.name}
                {...(olderContents ?? {
                  description: skill.description,
                  // A viewer may run the published version, not the current one.
                  versionNumber: canEdit ? skill.current_version_number : null,
                  instructions,
                  files,
                })}
                fileUrl={(path) => SWR_KEYS.userSkillFile(skillId, path)}
                edit={
                  canEdit && detail.data
                    ? {
                        detail: detail.data,
                        locked,
                        editing,
                        onEditingChange: setEditing,
                        onDirtyChange: setContentsDirty,
                        confirmLeave: unsaved.requestLeave,
                        onSaved: refresh,
                        versions: versions.data,
                        versionsFailed:
                          versions.error !== undefined && !versions.data,
                        refreshVersions: () => versions.mutate(),
                        canPublish: canChangeOrganizationAccess(
                          detail.data,
                          isGlobalHolder
                        ),
                        shownVersionId: olderContents
                          ? requestedVersionId
                          : null,
                        onVersionChange: showVersion,
                      }
                    : undefined
                }
                view={
                  !canEdit && listed?.source === "custom"
                    ? {
                        pluginId: skillId,
                        versions: versions.data,
                        runsVersionId,
                        shownVersionId: olderContents
                          ? requestedVersionId
                          : null,
                        onVersionChange: showVersion,
                        fileUrlAt: (versionId, path) =>
                          SWR_KEYS.pluginVersionFile(skillId, versionId, path),
                      }
                    : undefined
                }
              />
            ),
        },
      ]
    : null;

  return (
    <CustomizePanel
      trail={[skillsCrumb]}
      title={listed ? skillName(listed) : ""}
      description={meta}
      badge={listed && state ? statusBadge(listed, state) : undefined}
      loading={isPlugin || (!listed && (list.isLoading || list.isValidating))}
      error={
        // A failed background refresh keeps the loaded page, and an open
        // editor with it.
        (list.error && !list.data) || (detail.error && !detail.data)
          ? t("loadFailed")
          : false
      }
      notFound={
        list.data &&
        (!listed || hidden) &&
        detailCopy("notFoundMessage", { kind: "skill" })
      }
      tabs={tabs}
      tab={tab}
      fill
      onTabChange={(next) =>
        unsaved.requestLeave(() =>
          navigation.go(
            next === "overview" ? pageHref : `${pageHref}?tab=${next}`,
            { replace: true, scroll: false }
          )
        )
      }
      header={
        listed && {
          // The gear: an organization item's admin entry, for a user who
          // opens the admin skills; else Edit, for the owner or a Can edit
          // user, which opens the editor on Contents.
          edit:
            from !== "customize"
              ? undefined
              : orgItem && links?.admin
                ? links.admin
                : canChangeContent
                  ? {
                      label: headerCopy("edit", { kind: "skill" }),
                      onClick: () => setEditing(true),
                    }
                  : undefined,
          // In Customize only a Personal skill, the user's own, can be
          // deleted; Admin deletes the organization's.
          remove: (
            from === "admin"
              ? listed.can_delete
              : placement?.source.kind === "you"
          )
            ? {
                label: headerCopy("delete", { kind: "skill" }),
                onClick: () => removeModal.toggle(true),
              }
            : undefined,
          secondary:
            canEdit && !listed.marketplace?.personal
              ? {
                  label: t("share"),
                  onClick: () => setSharing("share"),
                }
              : undefined,
          // Add and Remove, the verbs of the skill's row.
          primary:
            state &&
            skillToggle(listed, state, enablement, {
              onLabel: actionCopy("disable"),
              offLabel: actionCopy("enable"),
            }),
          tryInChat:
            from === "customize" && chatName && state && isInstalled(state)
              ? { onClick: () => navigation.go(skillChatHref(chatName)) }
              : undefined,
          overflow:
            from === "customize" && overflow.length > 0
              ? {
                  label: stateCopy("menuLabel", { name: skillName(listed) }),
                  items: overflow,
                }
              : undefined,
        }
      }
    >
      <UnsavedChangesModal
        open={unsaved.confirmationOpen}
        onCancel={unsaved.cancelLeave}
        onDiscard={unsaved.discardAndLeave}
      />
      {skill && (
        <ShareSkillModal
          mode="edit"
          skillId={skill.id}
          fallbackTitle={skill.name}
          open={sharing !== null}
          toOrganization={sharing === "organization"}
          onClose={() => setSharing(null)}
          onSaved={() => void refresh()}
        />
      )}
      <removeModal.Provider>
        {skill && (
          <ConfirmEntityModal
            danger
            entityType={skillCopy("editor.deleteModal.entityType")}
            entityName={skill.name}
            additionalDetails={skillCopy("editor.delete.description")}
            actionButtonText={skillCopy(
              deletion.deleting
                ? "editor.deleteModal.pendingLabel"
                : "editor.deleteModal.label"
            )}
            onClose={() => {
              if (!deletion.deleting) removeModal.toggle(false);
            }}
            onSubmit={() => void remove()}
          />
        )}
      </removeModal.Provider>
    </CustomizePanel>
  );
}

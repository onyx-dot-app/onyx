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
import { SvgEdit, SvgShare, SvgXCircle } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import {
  adminSkillHref,
  customizeTabHref,
  pluginHref,
  skillHref,
} from "@/lib/customize/paths";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { refreshSkillLists } from "@/lib/skills/cache";
import {
  useNameInUseCopy,
  usePluginDelete,
  usePluginEnablement,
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
import { FactsCard } from "@/sections/customize/CustomizeDetailLayout";
import { useSkillAudience } from "@/sections/skills/useSkillAudience";
import CustomizePanel, {
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import MoreMenu from "@/sections/customize/MoreMenu";
import { skillIcon } from "@/sections/customize/skillIcon";
import { ConfirmEntityModal } from "@/sections/modals/ConfirmEntityModal";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import SkillVersionsTab from "@/sections/modals/skills/SkillVersionsTab";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import SkillInstallButton, {
  useRequiredBadge,
} from "@/sections/customize/SkillInstallButton";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import { SkillInstructionsPanel } from "@/sections/modals/SkillPreviewModal";

const TABS = ["overview", "contents", "versions"] as const;

type SkillPageTab = (typeof TABS)[number];

function parseTab(value: string | null): SkillPageTab {
  return TABS.find((tab) => tab === value) ?? "overview";
}

interface CustomizeSkillPageProps {
  skillId: string;
  /** The panel whose skills list the page sits under. */
  from?: "customize" | "admin";
}

/** One custom skill: Overview, Contents and Versions. Edit opens the editor
 * on the same route with `?edit=1`. */
export default function CustomizeSkillPage({
  skillId,
  from = "customize",
}: CustomizeSkillPageProps) {
  const t = useTranslations("customize.skillPage");
  const menuCopy = useTranslations("customize.skills.menu");
  const nameInUseCopy = useNameInUseCopy();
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
  const listed = list.data?.customs.find((item) => item.id === skillId);
  const requiredBadge = useRequiredBadge(listed);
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
  // Shared with the Versions tab, which owns the list's refreshes.
  const versions = useSWR<SkillVersion[]>(
    canEdit ? SWR_KEYS.pluginVersions(skillId) : null,
    errorHandlingFetcher
  );
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- redirects through the router to the plugin page once the skills list shows this id is a plugin
  useEffect(() => {
    if (isPlugin)
      navigation.go(pluginHref(skillId, undefined, from), { replace: true });
  }, [from, isPlugin, navigation, skillId]);
  const [sharing, setSharing] = useState(false);
  const [contentsDirty, setContentsDirty] = useState(false);
  const removeModal = useCreateModal();

  const skill = detail.data ?? (canEdit ? undefined : listed);
  const audience = useSkillAudience();
  const instructions =
    detail.data?.instructions_markdown ?? preview.data?.instructions_markdown;
  const files = detail.data?.files ?? preview.data?.files ?? null;
  const editing = canChangeContent && searchParams.get("edit") === "1";
  const unsaved = useUnsavedChangesGuard({ isDirty: editing && contentsDirty });
  const tab = editing ? "contents" : parseTab(searchParams.get("tab"));
  const requestedVersionId = editing ? null : searchParams.get("version");
  // An older version shows in the Contents tab, read-only. The detail, not
  // the separately cached list, decides which version is current, so the
  // current contents never show under another version's URL.
  const olderVersion = detail.data
    ? versions.data?.find(
        (version) =>
          version.id === requestedVersionId &&
          version.id !== detail.data?.current_version_id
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
      editing: false,
      shownVersionId: olderVersion.id,
    };
  const shownFiles = olderVersion ? (olderContents?.files ?? null) : files;
  const listHref =
    from === "admin" ? "/admin/skills" : customizeTabHref("skills");
  const pageHref =
    from === "admin" ? adminSkillHref(skillId) : skillHref(skillId);
  const mine = skill !== undefined && skill.owner?.id === user?.id;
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

  function showVersion(versionId: string): void {
    navigation.go(
      versionId === detail.data?.current_version_id
        ? `${pageHref}?tab=contents`
        : `${pageHref}?tab=contents&version=${versionId}`,
      { replace: true, scroll: false }
    );
  }

  async function remove(): Promise<void> {
    if (skill && (await deletion.remove(skill)))
      navigation.go(listHref, { replace: true });
  }

  const updated = skill?.updated_at ? new Date(skill.updated_at) : null;
  const meta = skill
    ? t("meta", {
        owner: mine
          ? t("ownerYou")
          : t("ownerEmail", { email: skill.owner?.email ?? "" }),
        version: skill.current_version_number ?? 1,
        // The live version needs its own words only when it is not this one.
        published:
          skill.published_version_number === null ||
          skill.published_version_number === skill.current_version_number
            ? "none"
            : String(skill.published_version_number),
        updated: updated
          ? format.dateTime(updated, { month: "short", day: "numeric" })
          : "",
      })
    : undefined;

  // The header's Uninstall shows only for an installed skill the user can
  // turn off; the menu offers it for every other skill the user can delete.
  const shown = listed ?? skill;
  const headerUninstalls =
    shown !== undefined && shown.can_toggle && enablement.enabledOf(shown);
  const menu: DropdownMenuItem[] = [
    ...(skill && canChangeContent
      ? [
          {
            kind: "action" as const,
            id: "edit",
            icon: SvgEdit,
            title: t("edit"),
            onSelect: () => setEditing(true),
          },
        ]
      : []),
    ...(skill?.can_delete && !headerUninstalls
      ? [
          {
            kind: "action" as const,
            id: "uninstall",
            icon: SvgXCircle,
            title: menuCopy("uninstall"),
            danger: true,
            onSelect: () => removeModal.toggle(true),
          },
        ]
      : []),
  ];
  const tabs: DetailTab<SkillPageTab>[] | null = skill
    ? [
        {
          value: "overview",
          label: t("tabs.overview"),
          // Overview shows who gets the skill and its SKILL.md, after a
          // warning when another skill keeps its name.
          content: (
            <Section gap={2} alignItems="stretch" height="auto">
              {skill.name_in_use && (
                <MessageCard
                  variant="warning"
                  title={nameInUseCopy(skill.name_in_use)}
                />
              )}
              <FactsCard facts={audience.facts(skill)} />
              {instructions === undefined ? (
                preview.error ? (
                  <MessageCard
                    variant="error"
                    title={t("contents.loadFailed")}
                  />
                ) : (
                  <IconLoader />
                )
              ) : (
                <SkillInstructionsPanel
                  instructionsMarkdown={
                    instructions || t("overview.noDescription")
                  }
                  frontmatter={{
                    name: skill.name,
                    description: skill.description,
                  }}
                  onEdit={canChangeContent ? () => setEditing(true) : undefined}
                />
              )}
            </Section>
          ),
        },
        {
          value: "contents",
          label: shownFiles
            ? t("tabs.contentsCount", { count: shownFiles.length + 1 })
            : t("tabs.contents"),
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
            ) : (requestedVersionId && (versions.isLoading || !detail.data)) ||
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
                  editing,
                })}
                detail={detail.data}
                locked={locked}
                onEditingChange={setEditing}
                onDirtyChange={setContentsDirty}
                confirmLeave={unsaved.requestLeave}
                onSaved={refresh}
                versions={versions.data}
                onVersionChange={showVersion}
              />
            ),
        },
        ...(canEdit && detail.data
          ? [
              {
                value: "versions" as const,
                label: t("tabs.versions"),
                marker: awaitsReview(detail.data)
                  ? skillCopy("modals.share.pendingReview.title")
                  : undefined,
                content: (
                  <SkillVersionsTab
                    skill={detail.data}
                    canPublish={canChangeOrganizationAccess(
                      detail.data,
                      isGlobalHolder
                    )}
                    onChanged={() => void refresh()}
                    onOpenVersion={showVersion}
                  />
                ),
              },
            ]
          : []),
      ]
    : null;

  return (
    <CustomizePanel
      trail={[skillsCrumb]}
      icon={skill ? skillIcon(skill) : undefined}
      title={skill?.name ?? t("title")}
      description={meta}
      badge={requiredBadge}
      loading={
        isPlugin ||
        list.isLoading ||
        (canEdit && detail.isLoading) ||
        // A skill made a moment ago can be missing from a stale list.
        (list.data !== undefined && !listed && list.isValidating)
      }
      error={
        // A failed background refresh keeps the loaded page, and an open
        // editor with it.
        (list.error && !list.data) ||
        (detail.error && !detail.data) ||
        (list.data && !listed && !list.isValidating)
          ? t("loadFailed")
          : false
      }
      tabs={tabs}
      tab={tab}
      onTabChange={(next) =>
        unsaved.requestLeave(() =>
          navigation.go(
            next === "overview" ? pageHref : `${pageHref}?tab=${next}`,
            { replace: true, scroll: false }
          )
        )
      }
      actions={
        skill && (
          <>
            <SkillInstallButton
              skill={listed ?? skill}
              enablement={enablement}
              // Uninstall deletes a skill the user can delete.
              onUninstall={
                skill.can_delete ? () => removeModal.toggle(true) : undefined
              }
            />
            {canEdit && !listed?.marketplace?.personal && (
              <Button
                prominence="secondary"
                icon={SvgShare}
                onClick={() => setSharing(true)}
              >
                {t("share")}
              </Button>
            )}
            {menu.length > 0 && (
              <MoreMenu header label={t("menu")} items={menu} />
            )}
          </>
        )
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
          open={sharing}
          onClose={() => setSharing(false)}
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

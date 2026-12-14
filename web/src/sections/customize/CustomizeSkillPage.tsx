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
import { useSkillName } from "@/lib/customize/hooks";
import {
  adminSkillHref,
  customizeTabHref,
  pluginHref,
  pluginSkillHref,
  skillHref,
} from "@/lib/customize/paths";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { refreshSkillLists } from "@/lib/skills/cache";
import {
  usePluginDelete,
  usePluginEnablement,
  useSkillProblemFact,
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
import MoreMenu from "@/sections/customize/MoreMenu";
import { ConfirmEntityModal } from "@/sections/modals/ConfirmEntityModal";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import SkillInstallButton, {
  buttonUninstalls,
} from "@/sections/customize/SkillInstallButton";
import { useRequiredBadge } from "@/sections/customize/CustomizeList";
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
  const menuCopy = useTranslations("customize.skills.menu");
  const detailCopy = useTranslations("customize.detail");
  const skillName = useSkillName();
  const problemFact = useSkillProblemFact();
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
  const requiredBadge = useRequiredBadge(state === "required");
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
  const versions = useSWR<SkillVersion[]>(
    canEdit ? SWR_KEYS.pluginVersions(skillId) : null,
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
      versionId === null || versionId === detail.data?.current_version_id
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
  const meta =
    listed && listed.source === "custom"
      ? t("meta", {
          owner: !listed.owner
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

  // The menu offers Uninstall for a skill the user can delete when the
  // header's button does not.
  const headerUninstalls = state !== undefined && buttonUninstalls(state);
  const menu: DropdownMenuItem[] = [
    ...(skill && canChangeContent
      ? [
          {
            kind: "action" as const,
            id: "edit",
            icon: SvgEdit,
            title: detailCopy("edit"),
            onSelect: () => setEditing(true),
          },
        ]
      : []),
    ...(listed?.can_delete && !headerUninstalls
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
          // The description beside why the user cannot use the skill, if
          // so, and who gets it.
          content: (
            <DetailOverview
              description={{ text: skill.description }}
              facts={[
                listed && state ? problemFact(listed, state) : null,
                ...audience.facts(skill),
              ]}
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
      badge={requiredBadge}
      loading={isPlugin || (!listed && (list.isLoading || list.isValidating))}
      error={
        // A failed background refresh keeps the loaded page, and an open
        // editor with it.
        (list.error && !list.data) || (detail.error && !detail.data)
          ? t("loadFailed")
          : false
      }
      notFound={
        list.data && !listed && detailCopy("notFoundMessage", { kind: "skill" })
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
        listed &&
        state && (
          <>
            <SkillInstallButton
              skill={listed}
              state={state}
              enablement={enablement}
              // Uninstall deletes a skill the user can delete.
              onUninstall={
                listed.can_delete ? () => removeModal.toggle(true) : undefined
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

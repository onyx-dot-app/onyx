"use client";

import { useEffect, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { useSkillVersions } from "@/lib/dev/useCatalogDetail";
import { hasExampleContent } from "@/lib/dev/catalogSimulation";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import useSWR, { useSWRConfig } from "swr";
import { Button, MessageCard } from "@opal/components";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useNavigation, useSearchParams } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import { useSkillActions, useSkillName } from "@/lib/customize/hooks";
import { skillChatHref } from "@/lib/chat/mentions";
import {
  adminSkillHref,
  customizeTabHref,
  pluginHref,
  pluginSkillHref,
  skillHref,
} from "@/lib/customize/paths";
import { isOrganizationSource, placeItem } from "@/lib/customize/placement";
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
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import { skillToggle } from "@/sections/customize/skillToggle";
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
  const listHref =
    from === "admin" ? "/admin/skills" : customizeTabHref("skills");
  const deletion = usePluginDelete({
    noun: "skill",
    onDeleted: () => navigation.go(listHref, { replace: true }),
  });
  const listed =
    list.data?.customs.find((item) => item.id === skillId) ??
    list.data?.builtins.find((item) => item.id === skillId);
  // Its place, as its row has it: an in-flight change shows at once.
  const placement =
    listed &&
    placeItem({
      kind: "skill",
      skill: { ...listed, enabled: enablement.enabledOf(listed) },
    });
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
  const example =
    canEdit && isFixtureId(skillId) && hasExampleContent(listed)
      ? listed
      : undefined;
  const detail = useSWR<SkillEditableDetail>(
    canEdit && !example ? SWR_KEYS.editablePlugin(skillId) : null,
    errorHandlingFetcher,
    { fallbackData: example }
  );
  // A viewer gets the version they run and the earlier ones, read-only.
  const versioned = canEdit || (listed?.source === "custom" && !isPlugin);
  const versions = useSkillVersions(versioned ? skillId : null);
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
  const skillActions = useSkillActions({
    enablement,
    onShare: (_skill, toOrganization) =>
      setSharing(toOrganization ? "organization" : "share"),
    onDelete: deletion.ask,
  });
  const stateCopy = useTranslations("customize.catalog.state");
  const actionCopy = useTranslations("customize.catalog.placement.actions");

  const skill = detail.data ?? (canEdit ? undefined : listed);
  const audience = useSkillAudience();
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
  // The version that Contents reads by its ID, so the body, the files and
  // Download are one version: for an editor, an older one, read-only; for a
  // viewer, the one the URL names, else the one they run.
  const readVersion = versions.data?.find((version) =>
    canEdit
      ? baseVersionId !== null &&
        version.id === requestedVersionId &&
        version.id !== baseVersionId
      : version.id === (requestedVersionId ?? runsVersionId)
  );
  const versionPreview = useSWR<SkillVersionPreview>(
    readVersion ? SWR_KEYS.pluginVersion(skillId, readVersion.id) : null,
    errorHandlingFetcher
  );
  // The running contents, for a skill with no versions to read, such as a
  // built-in, or when the versions fail to load.
  const preview = useSWR<SkillPreview>(
    listed &&
      !isPlugin &&
      !canEdit &&
      !readVersion &&
      !(versioned && versions.isLoading)
      ? SWR_KEYS.userSkillPreview(skillId)
      : null,
    errorHandlingFetcher
  );
  const instructions =
    detail.data?.instructions_markdown ?? preview.data?.instructions_markdown;
  const files = detail.data?.files ?? preview.data?.files ?? null;
  // A requested version the list does not hold, or a list that failed:
  // never fall back to the current contents under a version URL.
  const versionMissing =
    requestedVersionId !== null &&
    !versions.isLoading &&
    !versions.data?.some((version) => version.id === requestedVersionId);
  const readContents = readVersion &&
    versionPreview.data && {
      description: versionPreview.data.description,
      versionNumber: readVersion.version_number,
      instructions: versionPreview.data.instructions_markdown,
      files: versionPreview.data.files,
    };
  const versionsFailed = versions.error !== undefined && !versions.data;
  const shownFiles = readVersion ? (readContents?.files ?? null) : files;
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

  // The header reads the cached list, so it shows once, complete.
  const updated = listed?.updated_at ? new Date(listed.updated_at) : null;
  const actions = listed ? skillActions(listed, placement ?? null) : null;
  const meta =
    listed && listed.source === "custom"
      ? t("meta", {
          owner:
            // An organization item is the organization's, also for its
            // owner.
            !listed.owner ||
            (placement && isOrganizationSource(placement.source))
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
  const overflow = [actions?.move ?? null, actions?.marketplace ?? null].filter(
    (item) => item !== null
  );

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
            versionPreview.error || versionMissing ? (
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
                    void versionPreview.mutate();
                  }}
                >
                  {t("contents.retry")}
                </Button>
              </Section>
            ) : (requestedVersionId && canEdit && !detail.data) ||
              ((requestedVersionId || !canEdit) && versions.isLoading) ||
              (readVersion && !versionPreview.data) ? (
              <IconLoader />
            ) : !readContents && preview.error ? (
              <Section alignItems="start" gap={2} height="auto">
                <MessageCard variant="error" title={t("contents.loadFailed")} />
                <Button
                  prominence="secondary"
                  onClick={() => void preview.mutate()}
                >
                  {t("contents.retry")}
                </Button>
              </Section>
            ) : !readContents && !canEdit && preview.isLoading ? (
              <IconLoader />
            ) : (
              <SkillContentsTab
                name={skill.name}
                {...(readContents ?? {
                  description: skill.description,
                  // A viewer may run the published version, not the current one.
                  versionNumber: canEdit ? skill.current_version_number : null,
                  instructions,
                  files,
                })}
                fileUrl={(path) => SWR_KEYS.userSkillFile(skillId, path)}
                mode={
                  canEdit && detail.data
                    ? {
                        kind: "edit",
                        detail: detail.data,
                        locked,
                        editing,
                        onEditingChange: setEditing,
                        onDirtyChange: setContentsDirty,
                        confirmLeave: unsaved.requestLeave,
                        onSaved: refresh,
                        versions: versions.data,
                        versionsFailed,
                        refreshVersions: () => versions.mutate(),
                        canPublish: canChangeOrganizationAccess(
                          detail.data,
                          isGlobalHolder
                        ),
                        shownVersionId: readContents
                          ? requestedVersionId
                          : null,
                        onVersionChange: showVersion,
                      }
                    : !canEdit && listed?.source === "custom"
                      ? {
                          kind: "view",
                          pluginId: skillId,
                          versions: versions.data,
                          versionsFailed,
                          refreshVersions: () => versions.mutate(),
                          runsVersionId,
                          shownVersionId: readVersion?.id ?? null,
                          onVersionChange: showVersion,
                          fileUrlAt: (versionId, path) =>
                            SWR_KEYS.pluginVersionFile(
                              skillId,
                              versionId,
                              path
                            ),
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
      badge={
        listed &&
        statusBadge(
          listed,
          placement?.notes.some((note) => note.kind === "required")
        )
      }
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
              : actions?.admin && actions.adminHref
                ? { label: actions.admin.title, href: actions.adminHref }
                : canChangeContent
                  ? {
                      label: headerCopy("edit", { kind: "skill" }),
                      onClick: () => setEditing(true),
                    }
                  : undefined,
          // In Customize only a Personal skill, the user's own, can be
          // deleted; Admin deletes the organization's.
          remove: (from === "admin" ? listed.can_delete : actions?.delete)
            ? {
                label: headerCopy("delete", { kind: "skill" }),
                onClick: () => deletion.ask(listed),
              }
            : undefined,
          secondary: actions?.share
            ? {
                label: t("share"),
                onClick: () => setSharing("share"),
              }
            : undefined,
          // Enable and Disable, the verbs of the skill's row.
          primary: skillToggle(listed, placement ?? null, enablement, {
            onLabel: actionCopy("disable"),
            offLabel: actionCopy("enable"),
          }),
          tryInChat:
            from === "customize" && chatName && placement?.active
              ? {
                  onClick: () =>
                    unsaved.requestLeave(() =>
                      navigation.go(skillChatHref(chatName))
                    ),
                }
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
      {deletion.modal}
    </CustomizePanel>
  );
}

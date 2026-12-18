"use client";

import PagedList from "@/sections/customize/PagedList";
import type {
  PluginSkillSummary,
  SkillFileResponse,
} from "@onyx-ai/shared/api";
import {
  canManageSkill,
  canChangeOrganizationAccess,
  canShareSkill,
} from "@/lib/skills/sharing";
import { useEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import useSWR from "swr";
import {
  Button,
  LineItemButton,
  MessageCard,
  Text,
  useCreateModal,
  type DropdownMenuItem,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import {
  SvgDownload,
  SvgOrganization,
  SvgPackage,
  SvgUploadCloud,
} from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { escapeMarkdown, markdown } from "@opal/utils";
import { MENTION_TRIGGER, skillChatHref } from "@/lib/chat/mentions";
import { downloadPluginVersion } from "@/lib/skills/api";
import { useVersionFiles } from "@/sections/skills/VersionFiles";
import useUserSkills from "@/hooks/useUserSkills";
import { skillIcon } from "@/sections/customize/skillIcon";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  isCustomSkill,
  memberPluginEntries,
  panelPluginSkills,
  type MemberPluginEntry,
} from "@/lib/plugins/directory";
import { isInstalled } from "@/lib/customize/catalog";
import { usePanel, useSkillManageLinks } from "@/lib/customize/hooks";
import { placeItem } from "@/lib/customize/placement";
import { skillOrigin } from "@/lib/customize/sources";
import {
  adminSkillHref,
  parsePluginPageTab,
  pluginHref,
  pluginSkillHref,
  pluginsHref,
  skillHref,
  uploadPluginVersionHref,
  type PluginPageTab,
} from "@/lib/customize/paths";
import { usePluginDetail } from "@/lib/plugins/hooks";
import type { PluginDetail } from "@/lib/plugins/types";
import { errorHandlingFetcher } from "@/lib/fetcher";
import {
  useChatSkillName,
  useRefreshPluginLists,
  useSkillStatusBadge,
  usePluginDelete,
  usePluginEnablement,
} from "@/lib/skills/hooks";
import type {
  CustomSkill,
  Skill,
  SkillPreview,
  SkillVersion,
  SkillVersionPreview,
} from "@/lib/skills/types";
import { parseSkillMarkdown } from "@/lib/customize/skillMarkdown";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import SkillVersionsTab from "@/sections/modals/skills/SkillVersionsTab";
import { skillToggle } from "@/sections/customize/skillToggle";
import { skillInstallState } from "@/lib/customize/skills";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import { ConfirmEntityModal } from "@/sections/modals/ConfirmEntityModal";
import PluginActivityTab from "@/sections/plugins/PluginActivityTab";
import UploadPluginFlow from "@/sections/plugins/UploadPluginFlow";
import PluginTurnOnModal from "@/sections/modals/plugins/PluginTurnOnModal";
import { needsAttention } from "@/lib/plugins/needs";
import { pluginUnsupported } from "@/lib/plugins/support";
import PluginHookList from "@/sections/plugins/PluginHookList";
import PluginNeedList from "@/sections/plugins/PluginNeedList";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import DetailSection, {
  DetailSectionRow,
} from "@/sections/customize/DetailSection";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import { useSkillAudience } from "@/sections/skills/useSkillAudience";
import SkillVersionPicker from "@/sections/skills/SkillVersionPicker";
import useSkillVersionActions from "@/sections/skills/useSkillVersionActions";
import CustomizePanel, {
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";

interface PluginTabProps {
  entry: MemberPluginEntry;
}

// The Overview shows this many rows of a list, then a link to its tab.
const OVERVIEW_NEEDS = 3;

interface OverviewTabProps extends PluginTabProps {
  plugin: PluginDetail | null;
  onOpenSkill: (skill: PluginSkillSummary) => void;
  onShowTab: (tab: PluginPageTab) => void;
  onNeedsChanged: () => void;
}

/** The description, the first skills and the first integrations beside the
 * plugin's facts, with why the user cannot use the plugin. */
function OverviewTab({
  entry,
  plugin,
  onOpenSkill,
  onShowTab,
  onNeedsChanged,
}: OverviewTabProps) {
  const t = useTranslations("plugins.member.detail.overview");
  const tabCopy = useTranslations("plugins.member.detail.tabs");
  const customizeCopy = useTranslations("customize");
  const audience = useSkillAudience();
  const unusedCopy = useTranslations("plugins.upload.unusedParts");
  const manifest = plugin?.manifest ?? null;
  const chatSkillName = useChatSkillName();
  const chatNames = (plugin?.skills ?? [])
    .map((skill) => chatSkillName(entry.skill.id, skill.path))
    .filter((name) => name !== null)
    .map((name) => `${MENTION_TRIGGER}${name}`);
  // A lone chat name is a fact to copy. The skill rows show each name of
  // a plugin with more.
  const chatName = chatNames.length === 1 ? chatNames[0] : undefined;
  const skills = plugin?.skills ?? [];
  const needs = plugin?.needs ?? [];
  const author = manifest?.author?.name ?? manifest?.author?.email ?? null;
  const link = manifest?.homepage ?? manifest?.repository ?? null;
  const unsupported = plugin ? pluginUnsupported(plugin) : null;
  const notUsed = unsupported
    ? [
        ...unsupported.parts.map((part) => unusedCopy(part)),
        ...(unsupported.localServers > 0
          ? [t("localServers", { count: unsupported.localServers })]
          : []),
        ...(unsupported.remoteServers > 0
          ? [t("remoteServers", { count: unsupported.remoteServers })]
          : []),
        ...(unsupported.skippedHooks > 0
          ? [t("skippedHooks", { count: unsupported.skippedHooks })]
          : []),
      ]
    : [];
  return (
    <DetailOverview
      description={{ text: entry.skill.description || null }}
      facts={[
        chatName !== undefined && {
          label: t("inChat"),
          value: chatName,
          mono: true,
          oneLine: true,
          copy: {
            text: chatName,
            label: t("copyChatName", { name: chatName }),
          },
        },
        !!entry.skill.owner && {
          label: t("owner"),
          value: entry.skill.owner.email,
          oneLine: true,
        },
        ...audience.facts(entry.skill),
        entry.skill.needed_count > 0 && {
          label: customizeCopy("tabs.integrations"),
          value: customizeCopy("plugins.integrations", {
            available: entry.skill.available_count,
            needed: entry.skill.needed_count,
          }),
        },
        !!manifest?.version && { label: t("version"), value: manifest.version },
        !!author && { label: t("author"), value: author },
        !!link && {
          label: t("homepage"),
          value: link,
          mono: true,
          oneLine: true,
        },
        !!manifest?.license && { label: t("license"), value: manifest.license },
        notUsed.length > 0 && {
          label: t("notUsed"),
          value: notUsed.join(", "),
        },
      ]}
    >
      {/* Every skill is here, so the plugin needs no Skills tab. */}
      {plugin && skills.length > 0 && (
        <DetailSection title={tabCopy("skills")}>
          <DetailSectionRow label={tabCopy("skills")}>
            <PagedList items={skills}>
              {(shown) => (
                <SkillRows
                  pluginId={entry.skill.id}
                  skills={shown}
                  onOpenSkill={onOpenSkill}
                />
              )}
            </PagedList>
          </DetailSectionRow>
        </DetailSection>
      )}
      {needs.length > 0 && (
        <DetailSection
          title={customizeCopy("tabs.integrations")}
          footer={
            needs.length > OVERVIEW_NEEDS && (
              <Button
                size="sm"
                prominence="tertiary"
                onClick={() => onShowTab("integrations")}
              >
                {t("showAll", { count: needs.length })}
              </Button>
            )
          }
        >
          <DetailSectionRow label={customizeCopy("tabs.integrations")}>
            <PluginNeedList
              needs={needs.slice(0, OVERVIEW_NEEDS)}
              interactive
              onChanged={onNeedsChanged}
              embedded
            />
          </DetailSectionRow>
        </DetailSection>
      )}
    </DetailOverview>
  );
}

interface SkillRowsProps {
  pluginId: string;
  skills: readonly PluginSkillSummary[];
  onOpenSkill: (skill: PluginSkillSummary) => void;
}

/** One row for each skill of a plugin, which opens the skill. */
function SkillRows({ pluginId, skills, onOpenSkill }: SkillRowsProps) {
  const t = useTranslations("plugins.member.detail.skills");
  const customizeCopy = useTranslations("customize");
  const chatSkillName = useChatSkillName();
  // A skill that chat offers shows the name that picks it. The isolate
  // marks (LRI, PDI) keep the name left to right in a right-to-left
  // sentence.
  function summary(skill: PluginSkillSummary): string {
    const name = chatSkillName(pluginId, skill.path);
    return name === null
      ? skill.description
      : customizeCopy("skills.subtitle", {
          source: t("inChat", {
            name: `\u2066${MENTION_TRIGGER}${name}\u2069`,
          }),
          description: skill.description,
        });
  }
  return (
    <Section gap={0.25} alignItems="stretch" height="auto">
      {skills.map((skill) => (
        <LineItemButton
          key={skill.path}
          icon={skillIcon({ id: skill.path, ...skill })}
          title={skill.name}
          titleMaxLines={1}
          description={summary(skill)}
          descriptionMaxLines={1}
          aria-label={t("readAriaLabel", { name: skill.name })}
          onClick={() => onOpenSkill(skill)}
        />
      ))}
    </Section>
  );
}

interface FilesTabProps {
  skill: CustomSkill;
  /** The plugin's current version, which the tab opens on. */
  current: Pick<SkillVersion, "id" | "version_number">;
}

/** The files of one version of the plugin, for a user who can edit it: the
 * current version, or the one the user picks. The view takes the rest of
 * the window's height. */
function FilesTab({ skill, current }: FilesTabProps) {
  const t = useTranslations("customize.skillPage.contents");
  const versionsCopy = useTranslations("skills.modals.versions");
  const {
    data: versions,
    error: versionsError,
    mutate: refreshVersions,
  } = useSWR<SkillVersion[], Error>(
    SWR_KEYS.pluginVersions(skill.id),
    errorHandlingFetcher
  );
  // Only the labels: this tab does not restore or publish a version.
  const labels = useSkillVersionActions({
    skill,
    versions: versions ?? [],
    canPublish: false,
    publishSize: "md",
    onChanged: async () => {},
    refreshVersions: async () => undefined,
  });
  const [pickedId, setPickedId] = useState<string | null>(null);
  const shown = versions?.find((version) => version.id === pickedId) ?? current;
  const files = useVersionFiles({
    pluginId: skill.id,
    versionId: shown.id,
    compare: null,
    rendered: true,
  });
  return (
    <Section gap={2} alignItems="stretch" height="auto" grow={1}>
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="center"
        height="auto"
        gap={1}
      >
        {versions ? (
          <SkillVersionPicker
            versions={versions}
            shown={shown}
            currentVersionId={current.id}
            labels={labels}
            onPick={setPickedId}
          />
        ) : (
          <Text font="main-ui-action" color="text-04">
            {t("currentVersion", { number: current.version_number })}
          </Text>
        )}
        <Button
          prominence="tertiary"
          icon={SvgDownload}
          aria-label={t("download")}
          tooltip={t("download")}
          onClick={() => downloadPluginVersion(skill.id, skill.name, shown)}
        />
      </Section>
      {versionsError && !versions && (
        <Section alignItems="start" gap={2} height="auto">
          <MessageCard
            variant="error"
            title={versionsCopy("loadError.title")}
          />
          <Button prominence="secondary" onClick={() => void refreshVersions()}>
            {t("retry")}
          </Button>
        </Section>
      )}
      {files.node}
    </Section>
  );
}

interface HooksTabProps {
  plugin: PluginDetail;
}

function HooksTab({ plugin }: HooksTabProps) {
  const t = useTranslations("plugins.hooks");
  return (
    <Section gap={1} alignItems="stretch" height="auto">
      <Text as="p" font="secondary-body" color="text-03">
        {t("intro")}
      </Text>
      <PluginHookList hooks={plugin.hooks} />
    </Section>
  );
}

interface IntegrationsTabProps {
  name: string;
  plugin: PluginDetail;
  onChanged: () => void;
}

function IntegrationsTab({ name, plugin, onChanged }: IntegrationsTabProps) {
  const t = useTranslations("plugins.needs");
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Text as="p" font="secondary-body" color="text-03">
        {t("intro", { name })}
      </Text>
      <PluginNeedList
        needs={plugin.needs}
        interactive
        openRows
        onChanged={onChanged}
      />
    </Section>
  );
}

interface PluginSkillContentsProps {
  pluginId: string;
  pluginName: string;
  skill: PluginSkillSummary;
  /** Where the skill changes: in a new upload of its plugin, or in GitHub. */
  changeNote: string;
  /** The plugin has versions: a built-in has none. */
  versioned: boolean;
  /** The version on show; null shows the one the user runs. */
  shownVersionId: string | null;
  onVersionChange: (versionId: string | null) => void;
}

/** The skill page's Contents tab for one skill of a plugin, read-only, with
 * Download and the plugin's versions that the user may read: the one they
 * run and the earlier ones. */
function PluginSkillContents({
  pluginId,
  pluginName,
  skill,
  changeNote,
  versioned,
  shownVersionId,
  onVersionChange,
}: PluginSkillContentsProps) {
  const t = useTranslations("plugins.member.detail.skills");
  const { data, error, isLoading } = useSWR<SkillPreview, Error>(
    SWR_KEYS.userSkillPreview(pluginId, skill.path),
    errorHandlingFetcher
  );
  const versions = useSWR<SkillVersion[], Error>(
    versioned ? SWR_KEYS.pluginVersions(pluginId) : null,
    errorHandlingFetcher
  );
  const runsVersionId =
    versions.data?.find((version) => version.user_runs)?.id ?? null;
  const olderId =
    shownVersionId !== null && shownVersionId !== runsVersionId
      ? (versions.data?.find((version) => version.id === shownVersionId)?.id ??
        null)
      : null;
  // An earlier version: the skill's files in the plugin's files, and its
  // SKILL.md.
  const olderVersion = useSWR<SkillVersionPreview, Error>(
    olderId ? SWR_KEYS.pluginVersion(pluginId, olderId) : null,
    errorHandlingFetcher
  );
  const olderSkillMd = useSWR<SkillFileResponse, Error>(
    olderId
      ? SWR_KEYS.pluginVersionFile(pluginId, olderId, `${skill.path}/SKILL.md`)
      : null,
    errorHandlingFetcher
  );
  const folder = `${skill.path}/`;
  const olderText = olderSkillMd.data?.text ?? null;
  const olderParsed = olderText === null ? null : parseSkillMarkdown(olderText);
  const older =
    olderId && olderVersion.data && olderParsed
      ? {
          description: olderParsed.ok ? olderParsed.description : "",
          instructions: olderParsed.ok ? olderParsed.instructions : olderText,
          files: olderVersion.data.files
            .filter(
              (file) =>
                file.path.startsWith(folder) &&
                file.path !== `${folder}SKILL.md`
            )
            .map((file) => ({ ...file, path: file.path.slice(folder.length) })),
        }
      : null;
  if (isLoading || olderVersion.isLoading || olderSkillMd.isLoading)
    return <IconLoader />;
  // A version that has no such skill, or a failed read.
  if (error || !data || (olderId && !older))
    return <MessageCard variant="error" title={t("readFailed")} />;
  return (
    <Section gap={2} alignItems="stretch" height="auto" grow={1}>
      <Text as="p" font="secondary-body" color="text-03">
        {changeNote}
      </Text>
      <SkillContentsTab
        name={skill.name}
        description={older?.description ?? skill.description}
        versionNumber={null}
        instructions={older?.instructions ?? data.instructions_markdown}
        files={older?.files ?? data.files}
        fileUrl={(path) =>
          SWR_KEYS.userSkillFile(pluginId, `${skill.path}/${path}`)
        }
        view={
          versioned
            ? {
                pluginId,
                versions: versions.data,
                runsVersionId,
                shownVersionId: olderId,
                onVersionChange,
                fileUrlAt: (versionId, path) =>
                  SWR_KEYS.pluginVersionFile(
                    pluginId,
                    versionId,
                    `${skill.path}/${path}`
                  ),
                // The bundle is the whole plugin's: no route scopes it to
                // one skill.
                bundle: {
                  name: pluginName,
                  label: t("downloadPlugin", { plugin: pluginName }),
                },
              }
            : undefined
        }
      />
    </Section>
  );
}

interface MemberPluginDetailPageProps {
  pluginId: string;
}

/** A plugin, or one of its skills with `?skill=`, under Plugins. Its links
 * stay in the panel that the page sits in. */
export default function MemberPluginDetailPage({
  pluginId,
}: MemberPluginDetailPageProps) {
  const t = useTranslations("plugins.member.detail");
  const pageCopy = useTranslations("customize.pluginPage");
  const skillCopy = useTranslations("plugins.member.detail.skills");
  const skillPageCopy = useTranslations("customize.skillPage");
  const audience = useSkillAudience();
  const locale = useLocale();
  const detailCopy = useTranslations("customize.detail");
  const headerCopy = useTranslations("customize.detail.header");
  const actionCopy = useTranslations("customize.catalog.placement.actions");
  const stateCopy = useTranslations("customize.catalog.state");
  const navigation = useNavigation();
  const panel = usePanel();
  const searchParams = useSearchParams();
  const base = pluginHref(pluginId, undefined, panel);
  const pluginsCrumb = useListCrumb("plugins");
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_PLUGINS);
  const manageLinks = useSkillManageLinks();
  const skills = useUserSkills();
  const listed = panelPluginSkills(skills.data, panel).find(
    (skill) => skill.id === pluginId
  );
  const [entry] = listed ? memberPluginEntries([listed], locale) : [];
  const isPlugin = entry?.skill.kind === "plugin";
  const detail = usePluginDetail(isPlugin ? pluginId : null);
  // The list holds the plugin's skills and needs, so the tabs and a skill's
  // page show at once; the detail refreshes them.
  const plugin = isPlugin
    ? (detail.data?.plugin ?? entry?.skill.plugin ?? null)
    : null;
  const refreshLists = useRefreshPluginLists();
  // The share dialog, as Share or as Move or Request for organization.
  const [sharing, setSharing] = useState<"share" | "organization" | null>(null);
  const deletion = usePluginDelete({ noun: "plugin" });
  const removeModal = useCreateModal();
  const removeCopy = useTranslations("plugins.member.detail.remove");
  const [turnedOn, setTurnedOn] = useState<Skill | null>(null);
  const enablement = usePluginEnablement(skills.refresh, (updated) => {
    if (isPlugin) void detail.refresh();
    if (needsAttention(updated.plugin?.needs ?? [])) setTurnedOn(updated);
  });
  // An in-flight install or uninstall shows at once.
  const state =
    entry &&
    skillInstallState({
      ...entry.skill,
      enabled: enablement.enabledOf(entry.skill),
    });
  const statusBadge = useSkillStatusBadge();
  const badge = entry && state ? statusBadge(entry.skill, state) : undefined;
  const loading = !entry && (skills.isLoading || skills.isValidating);
  const skillOnlyId =
    skills.data && entry !== undefined && !isPlugin
      ? entry.skill.id
      : undefined;
  const listHref = pluginsHref(panel);
  useEffect(() => {
    if (skillOnlyId)
      navigation.go(
        panel === "admin"
          ? adminSkillHref(skillOnlyId)
          : skillHref(skillOnlyId),
        { replace: true }
      );
  }, [panel, navigation, skillOnlyId]);
  const skill = entry?.skill;
  const origin = skill && skillOrigin(skill);
  // The GitHub marketplace that syncs the plugin.
  const marketplace =
    origin?.kind === "marketplace" ? origin.marketplace : null;
  const canEdit = skill !== undefined && canManageSkill(skill);
  const skillCount = plugin?.skills.length ?? 0;
  const needCount = plugin?.needs.length ?? 0;
  const hookCount = plugin?.hooks.length ?? 0;
  async function refresh(): Promise<void> {
    await Promise.all([skills.refresh(), isPlugin ? detail.refresh() : null]);
  }

  function openSkillPage(target: PluginSkillSummary): void {
    navigation.go(pluginSkillHref(base, target.path));
  }
  function showTab(next: PluginPageTab): void {
    navigation.go(next === "overview" ? base : `${base}?tab=${next}`, {
      replace: true,
      scroll: false,
    });
  }
  function needsChanged(): void {
    void detail.refresh();
    refreshLists();
  }

  const tabs: DetailTab<PluginPageTab>[] | null = entry
    ? [
        {
          value: "overview",
          label: t("tabs.overview"),
          content: (
            <OverviewTab
              entry={entry}
              plugin={plugin}
              onOpenSkill={openSkillPage}
              onShowTab={showTab}
              onNeedsChanged={needsChanged}
            />
          ),
        },
        ...(plugin && needCount > 0
          ? [
              {
                value: "integrations" as const,
                label: pageCopy("tabs.integrations", { count: needCount }),
                content: (
                  <IntegrationsTab
                    name={skill?.name ?? ""}
                    plugin={plugin}
                    onChanged={needsChanged}
                  />
                ),
              },
            ]
          : []),
        ...(plugin && hookCount > 0
          ? [
              {
                value: "hooks" as const,
                label: pageCopy("tabs.hooks", { count: hookCount }),
                content: <HooksTab plugin={plugin} />,
              },
            ]
          : []),
        ...(skill &&
        canEdit &&
        isCustomSkill(skill) &&
        skill.current_version_id !== null &&
        skill.current_version_number !== null
          ? [
              {
                value: "files" as const,
                label: t("tabs.files"),
                content: (
                  <FilesTab
                    skill={skill}
                    current={{
                      id: skill.current_version_id,
                      version_number: skill.current_version_number,
                    }}
                  />
                ),
              },
            ]
          : []),
        ...(skill && canEdit && isCustomSkill(skill)
          ? [
              {
                value: "versions" as const,
                label: t("tabs.versions"),
                content: (
                  <SkillVersionsTab
                    skill={skill}
                    canPublish={canChangeOrganizationAccess(
                      skill,
                      isGlobalHolder
                    )}
                    onChanged={refresh}
                  />
                ),
              },
              {
                value: "activity" as const,
                label: t("tabs.activity"),
                content: <PluginActivityTab pluginId={skill.id} />,
              },
            ]
          : []),
      ]
    : null;
  async function remove(): Promise<void> {
    if (skill && (await deletion.remove(skill)))
      navigation.go(listHref, { replace: true });
  }

  const tab = parsePluginPageTab(searchParams.get("tab"));
  const openSkillPath = searchParams.get("skill");
  const skillTab =
    searchParams.get("tab") === "contents" ? "contents" : "overview";
  const openSkill = openSkillPath
    ? plugin?.skills.find((candidate) => candidate.path === openSkillPath)
    : undefined;
  const chatSkillName = useChatSkillName();
  const openSkillName = openSkill
    ? chatSkillName(pluginId, openSkill.path)
    : null;
  const openSkillChatName =
    openSkillName === null ? null : `${MENTION_TRIGGER}${openSkillName}`;
  const builtIn = origin?.kind === "builtin";

  const pluginCrumb = entry && { label: entry.skill.name, href: base };
  const turnOnModal = turnedOn && (
    <PluginTurnOnModal plugin={turnedOn} onClose={() => setTurnedOn(null)} />
  );

  // A new version uploads on its own page, under the plugin.
  if (entry && pluginCrumb && canEdit && searchParams.has("upload"))
    return (
      <UploadPluginFlow
        pluginId={pluginId}
        onClose={() => navigation.go(base)}
        page={{ trail: [pluginsCrumb, pluginCrumb] }}
      />
    );

  // The "…" links, labeled by what the user can do on the page they open,
  // and the gear to the plugin's admin entry. Only Customize has them.
  const placement =
    entry && panel === "customize"
      ? placeItem({ kind: "plugin", skill: entry.skill })
      : null;
  const links = entry && placement ? manageLinks(entry.skill, placement) : null;
  const overflow: DropdownMenuItem[] = [
    // GitHub holds a synced plugin's files: an upload would make another
    // plugin.
    ...(isPlugin &&
    skill &&
    canEdit &&
    isCustomSkill(skill) &&
    !skill.content_locked
      ? [
          {
            kind: "action" as const,
            id: "upload-version",
            icon: SvgUploadCloud,
            title: t("actions.uploadVersion"),
            onSelect: () =>
              navigation.go(uploadPluginVersionHref(pluginId, panel)),
          },
        ]
      : []),
    ...(links?.moveLabel && skill && canShareSkill(skill)
      ? [
          {
            kind: "action" as const,
            id: "move",
            icon: SvgOrganization,
            title: links.moveLabel,
            // The share dialog holds the organization's access.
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

  // A plugin's skill has the skill page's Overview and Contents, read-only,
  // and the plugin's Add or Remove, which acts on the whole plugin.
  if (entry && pluginCrumb && openSkill)
    return (
      <CustomizePanel
        trail={[pluginsCrumb, pluginCrumb]}
        title={openSkill.name}
        badge={badge}
        // The plugin's own page names where the plugin comes from.
        description={markdown(
          skillCopy("partOf", {
            plugin: `[${escapeMarkdown(entry.skill.name)}](${base})`,
          })
        )}
        header={{
          primary:
            state &&
            skillToggle(entry.skill, state, enablement, {
              onLabel: pageCopy("disablePlugin"),
              offLabel: pageCopy("enablePlugin"),
              tooltip: skillCopy("installNotice", {
                plugin: entry.skill.name,
              }),
            }),
          // The skill's chat, once its plugin is on.
          tryInChat:
            panel === "customize" &&
            openSkillName !== null &&
            state &&
            isInstalled(state)
              ? {
                  onClick: () => navigation.go(skillChatHref(openSkillName)),
                }
              : undefined,
        }}
        loading={false}
        error={false}
        fill
        tabs={[
          {
            value: "overview",
            label: skillPageCopy("tabs.overview"),
            content: (
              <DetailOverview
                description={{ text: openSkill.description }}
                facts={[
                  openSkillChatName !== null && {
                    label: t("overview.inChat"),
                    value: openSkillChatName,
                    mono: true,
                    copy: {
                      text: openSkillChatName,
                      label: t("overview.copyChatName", {
                        name: openSkillChatName,
                      }),
                    },
                  },
                  ...audience.facts(entry.skill),
                ]}
              />
            ),
          },
          {
            value: "contents",
            label: skillPageCopy("tabs.contents"),
            content: (
              <PluginSkillContents
                pluginId={pluginId}
                pluginName={entry.skill.name}
                skill={openSkill}
                versioned={!builtIn}
                shownVersionId={searchParams.get("version")}
                onVersionChange={(versionId) =>
                  navigation.go(
                    versionId === null
                      ? pluginSkillHref(base, openSkill.path, "contents")
                      : `${pluginSkillHref(base, openSkill.path, "contents")}&version=${versionId}`,
                    { replace: true, scroll: false }
                  )
                }
                changeNote={
                  builtIn
                    ? skillCopy("editBuiltIn", { plugin: entry.skill.name })
                    : marketplace
                      ? skillCopy("editSynced", {
                          repository:
                            marketplace.repository ?? marketplace.name,
                        })
                      : skillCopy("editUploaded", { plugin: entry.skill.name })
                }
              />
            ),
          },
        ]}
        tab={skillTab}
        onTabChange={(next) =>
          navigation.go(pluginSkillHref(base, openSkill.path, next), {
            replace: true,
            scroll: false,
          })
        }
      >
        {turnOnModal}
      </CustomizePanel>
    );

  return (
    <CustomizePanel
      trail={[pluginsCrumb]}
      title={skill?.name ?? ""}
      badge={badge}
      loading={loading || skillOnlyId !== undefined}
      error={skills.error && !skills.data ? t("loadFailed") : false}
      notFound={
        skills.data &&
        (!entry
          ? detailCopy("notFoundMessage", { kind: "plugin" })
          : openSkillPath !== null &&
            !openSkill &&
            detailCopy("notFoundMessage", { kind: "skill" }))
      }
      tabs={tabs}
      tab={tab}
      fill
      onTabChange={showTab}
      header={
        entry && {
          // The gear opens the admin entry of an organization's plugin, for
          // whoever can open it.
          edit: links?.admin
            ? { label: links.admin.label, href: links.admin.href }
            : undefined,
          // In Customize only a Personal plugin can be deleted; the
          // organization's are deleted in Admin.
          remove: (
            panel === "customize"
              ? placement?.source.kind === "you"
              : skill?.can_delete
          )
            ? {
                label: headerCopy("delete", { kind: "plugin" }),
                onClick: () => removeModal.toggle(true),
              }
            : undefined,
          secondary:
            skill && canShareSkill(skill)
              ? {
                  label: t("actions.share"),
                  onClick: () => setSharing("share"),
                }
              : undefined,
          primary:
            state &&
            skillToggle(entry.skill, state, enablement, {
              onLabel: actionCopy("disable"),
              offLabel: actionCopy("enable"),
            }),
          overflow:
            overflow.length > 0
              ? {
                  label: stateCopy("menuLabel", { name: entry.skill.name }),
                  items: overflow,
                }
              : undefined,
        }
      }
    >
      {skill && canShareSkill(skill) && (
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
            entityType={removeCopy("entityType")}
            entityName={skill.name}
            additionalDetails={removeCopy("description")}
            actionButtonText={removeCopy(
              deletion.deleting ? "pending" : "submit"
            )}
            onClose={() => {
              if (!deletion.deleting) removeModal.toggle(false);
            }}
            onSubmit={() => void remove()}
          />
        )}
      </removeModal.Provider>
      {turnOnModal}
    </CustomizePanel>
  );
}

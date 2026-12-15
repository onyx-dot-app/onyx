"use client";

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
  Card,
  LineItemButton,
  MessageCard,
  Text,
  useCreateModal,
  type DropdownMenuItem,
  type TableColumn,
} from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import {
  SvgDownload,
  SvgEdit,
  SvgFileText,
  SvgShare,
  SvgTrash,
  SvgUploadCloud,
} from "@opal/icons";
import { MENTION_TRIGGER } from "@/lib/chat/mentions";
import { downloadPluginVersion } from "@/lib/skills/api";
import { useVersionFiles } from "@/sections/skills/VersionFiles";
import { useNavigation, useSearchParams } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import { skillIcon } from "@/sections/customize/skillIcon";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  isCustomSkill,
  memberPluginEntries,
  panelPluginSkills,
  type MemberPluginEntry,
} from "@/lib/plugins/directory";
import { searchItems } from "@/lib/customize/catalog";
import { usePanel } from "@/lib/customize/hooks";
import { skillOrigin } from "@/lib/customize/sources";
import {
  adminSkillHref,
  parsePluginPageTab,
  pluginHref,
  pluginSkillHref,
  pluginsHref,
  skillHref,
  uploadPluginVersionHref,
  PLUGIN_FILE_EDITOR,
  type PluginPageTab,
} from "@/lib/customize/paths";
import { usePluginDetail } from "@/lib/plugins/hooks";
import { needsAttention } from "@/lib/plugins/needs";
import type { PluginDetail, PluginSkillSummary } from "@/lib/plugins/types";
import { errorHandlingFetcher } from "@/lib/fetcher";
import {
  useChatSkillName,
  useRefreshPluginLists,
  useSkillProblemFact,
  usePluginDelete,
  usePluginEnablement,
} from "@/lib/skills/hooks";
import type {
  CustomSkill,
  Skill,
  SkillPreview,
  SkillVersion,
} from "@/lib/skills/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import SkillVersionsTab from "@/sections/modals/skills/SkillVersionsTab";
import SkillInstallButton from "@/sections/customize/SkillInstallButton";
import {
  CustomizeEmpty,
  useRequiredBadge,
} from "@/sections/customize/CustomizeList";
import { skillInstallState } from "@/lib/customize/skills";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import { ConfirmEntityModal } from "@/sections/modals/ConfirmEntityModal";
import UploadPluginFlow from "@/sections/plugins/UploadPluginFlow";
import PluginTurnOnModal from "@/sections/modals/plugins/PluginTurnOnModal";
import { pluginUnsupported } from "@/lib/plugins/support";
import PluginHookList from "@/sections/plugins/PluginHookList";
import PluginNeedList from "@/sections/plugins/PluginNeedList";
import {
  BackLink,
  DetailOverview,
} from "@/sections/customize/CustomizeDetailLayout";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import { useSkillAudience } from "@/sections/skills/useSkillAudience";
import SkillVersionPicker from "@/sections/skills/SkillVersionPicker";
import useSkillVersionActions from "@/sections/skills/useSkillVersionActions";
import MoreMenu from "@/sections/customize/MoreMenu";
import CustomizePanel, {
  PanelSection,
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { useListBack } from "@/sections/customize/useListCrumb";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";

interface PluginTabProps {
  entry: MemberPluginEntry;
}

// The Overview shows this many rows of a list, then a link to its tab.
const OVERVIEW_SKILLS = 5;
const OVERVIEW_NEEDS = 3;

interface OverviewTabProps extends PluginTabProps {
  plugin: PluginDetail | null;
  onOpenSkill: (skill: PluginSkillSummary) => void;
  onShowTab: (tab: PluginPageTab) => void;
  onNeedsChanged: () => void;
}

/** The description, the first skills and the first integrations beside the
 * plugin's short facts, with why the user cannot use the plugin. */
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
  const problemFact = useSkillProblemFact();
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
      stackedFacts
      facts={[
        problemFact(entry.skill, entry.state),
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
      {plugin && skills.length > 0 && (
        <PanelSection
          title={tabCopy("skills")}
          action={
            skills.length > OVERVIEW_SKILLS && (
              <Button
                size="sm"
                prominence="tertiary"
                onClick={() => onShowTab("skills")}
              >
                {t("showAll", { count: skills.length })}
              </Button>
            )
          }
        >
          <Card
            padding={1}
            rounding={4}
            border="solid"
            color="background-tint-01"
          >
            <SkillRows
              pluginId={entry.skill.id}
              skills={skills.slice(0, OVERVIEW_SKILLS)}
              onOpenSkill={onOpenSkill}
            />
          </Card>
        </PanelSection>
      )}
      {needs.length > 0 && (
        <PanelSection
          title={customizeCopy("tabs.integrations")}
          action={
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
          <PluginNeedList
            needs={needs.slice(0, OVERVIEW_NEEDS)}
            interactive
            onChanged={onNeedsChanged}
            embedded
          />
        </PanelSection>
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
  // A skill that chat offers shows the name that picks it.
  function summary(skill: PluginSkillSummary): string {
    const name = chatSkillName(pluginId, skill.path);
    return name === null
      ? skill.description
      : customizeCopy("skills.subtitle", {
          source: t("inChat", { name: `${MENTION_TRIGGER}${name}` }),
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

interface SkillsTabProps {
  pluginId: string;
  plugin: PluginDetail;
  onOpenSkill: (skill: PluginSkillSummary) => void;
}

/** The skills of a plugin in a table that a search filters by name and
 * description. A row opens its skill. */
function SkillsTab({ pluginId, plugin, onOpenSkill }: SkillsTabProps) {
  const t = useTranslations("plugins.member.detail");
  const tableCopy = useTranslations("skills.adminTable");
  const listCopy = useTranslations("customize.skills");
  const emptyCopy = useTranslations("skills.page.empty.noMatches");
  const locale = useLocale();
  const chatSkillName = useChatSkillName();
  const [query, setQuery] = useState("");
  const shown = searchItems(
    plugin.skills,
    query,
    locale,
    (skill) => `${skill.name}\n${skill.description}`
  );
  const columns: TableColumn<PluginSkillSummary>[] = [
    {
      kind: "data",
      field: "name",
      title: tableCopy("columns.name"),
      weight: 65,
      cell: (name, skill) => (
        <AdminNameCell
          icon={skillIcon({ id: skill.path, ...skill })}
          title={name}
          description={skill.description || undefined}
        />
      ),
    },
    {
      kind: "display",
      id: "chat",
      title: t("skills.chatColumn"),
      width: { weight: 35 },
      cell: (skill) => {
        const name = chatSkillName(pluginId, skill.path);
        return (
          name !== null && (
            <Text
              font="main-ui-mono"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
              {`${MENTION_TRIGGER}${name}`}
            </Text>
          )
        );
      },
    },
  ];
  return (
    <AdminTable
      label={t("tabs.skills")}
      items={[...shown]}
      columns={columns}
      getRowId={(skill) => skill.path}
      onRowClick={onOpenSkill}
      getRowLabel={(skill) => t("skills.readAriaLabel", { name: skill.name })}
      search={{
        value: query,
        onChange: setQuery,
        placeholder: listCopy("search"),
      }}
      emptyState={
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={emptyCopy("title")}
          description={emptyCopy("description")}
        />
      }
    />
  );
}

// The rem above and below the files view: the page header, the tabs, the
// version row and the page's bottom space.
const FILES_WINDOW_OFFSET = 24;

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
    windowOffset: FILES_WINDOW_OFFSET,
    rendered: true,
  });
  return (
    <Section gap={2} alignItems="stretch" height="auto">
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
      <PluginNeedList needs={plugin.needs} interactive onChanged={onChanged} />
    </Section>
  );
}

interface PluginSkillContentsProps {
  pluginId: string;
  skill: PluginSkillSummary;
  /** Where the skill changes: in a new upload of its plugin, or in GitHub. */
  changeNote: string;
}

/** The skill page's Contents tab for one skill of a plugin, read-only. */
function PluginSkillContents({
  pluginId,
  skill,
  changeNote,
}: PluginSkillContentsProps) {
  const t = useTranslations("plugins.member.detail.skills");
  const { data, error, isLoading } = useSWR<SkillPreview, Error>(
    SWR_KEYS.userSkillPreview(pluginId, skill.path),
    errorHandlingFetcher
  );
  if (isLoading) return <IconLoader />;
  if (error || !data)
    return <MessageCard variant="error" title={t("readFailed")} />;
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Text as="p" font="secondary-body" color="text-03">
        {changeNote}
      </Text>
      <SkillContentsTab
        name={skill.name}
        description={skill.description}
        versionNumber={null}
        instructions={data.instructions_markdown}
        files={data.files}
        fileUrl={(path) =>
          SWR_KEYS.userSkillFile(pluginId, `${skill.path}/${path}`)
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
  const problemFact = useSkillProblemFact();
  const locale = useLocale();
  const detailCopy = useTranslations("customize.detail");
  const navigation = useNavigation();
  const panel = usePanel();
  const searchParams = useSearchParams();
  const base = pluginHref(pluginId, undefined, panel);
  const listBack = useListBack("plugins");
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_PLUGINS);
  const { isAdmin } = useUser();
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
  const [turnedOn, setTurnedOn] = useState<Skill | null>(null);
  const [sharing, setSharing] = useState(false);
  const deletion = usePluginDelete({ noun: "plugin" });
  const removeModal = useCreateModal();
  const removeCopy = useTranslations("plugins.member.detail.remove");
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
  const requiredBadge = useRequiredBadge(state === "required");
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
        ...(plugin && skillCount > 0
          ? [
              {
                value: "skills" as const,
                label: pageCopy("tabs.skills", { count: skillCount }),
                content: (
                  <SkillsTab
                    pluginId={pluginId}
                    plugin={plugin}
                    onOpenSkill={openSkillPage}
                  />
                ),
              },
            ]
          : []),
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
            ]
          : []),
      ]
    : null;
  async function remove(): Promise<void> {
    if (skill && (await deletion.remove(skill)))
      navigation.go(listHref, { replace: true });
  }

  const currentVersionId = skill?.current_version_id ?? null;
  const menu: DropdownMenuItem[] = [
    // Only an admin opens the admin panel's plugin pages.
    ...(panel === "customize" && isAdmin && canEdit
      ? [
          {
            kind: "action" as const,
            id: "edit",
            icon: SvgEdit,
            title: detailCopy("edit"),
            href: pluginHref(pluginId, undefined, "admin"),
          },
        ]
      : []),
    // GitHub holds a synced plugin's files: an upload would make another plugin.
    ...(canEdit && isPlugin && !skill.content_locked
      ? [
          {
            kind: "action" as const,
            id: "upload",
            icon: SvgUploadCloud,
            title: t("actions.uploadVersion"),
            onSelect: () =>
              navigation.go(uploadPluginVersionHref(pluginId, panel)),
          },
        ]
      : []),
    // The editor opens the files of the current version.
    ...(canEdit && isPlugin && !skill.content_locked && currentVersionId
      ? [
          {
            kind: "action" as const,
            id: "edit-files",
            icon: SvgFileText,
            title: t("actions.editFiles"),
            onSelect: () =>
              navigation.go(
                uploadPluginVersionHref(pluginId, panel, PLUGIN_FILE_EDITOR)
              ),
          },
        ]
      : []),
    ...(skill?.can_delete
      ? [
          {
            kind: "group" as const,
            items: [
              {
                kind: "action" as const,
                id: "remove",
                icon: SvgTrash,
                title: t("actions.remove"),
                danger: true,
                onSelect: () => removeModal.toggle(true),
              },
            ],
          },
        ]
      : []),
  ];

  const tab = parsePluginPageTab(searchParams.get("tab"));
  const openSkillPath = searchParams.get("skill");
  const skillTab =
    searchParams.get("tab") === "contents" ? "contents" : "overview";
  const openSkill = openSkillPath
    ? plugin?.skills.find((candidate) => candidate.path === openSkillPath)
    : undefined;
  const chatSkillName = useChatSkillName();
  const openSkillChatName = openSkill
    ? chatSkillName(pluginId, openSkill.path)
    : null;
  const builtIn = origin?.kind === "builtin";

  // A new version uploads on its own page, with a link back to the plugin.
  if (entry && canEdit && searchParams.has("upload"))
    return (
      <UploadPluginFlow
        pluginId={pluginId}
        editor={
          searchParams.get("upload") === PLUGIN_FILE_EDITOR && currentVersionId
            ? { kind: "edit", versionId: currentVersionId }
            : undefined
        }
        onClose={() => navigation.go(base)}
        page={{ back: <BackLink to={base} label={entry.skill.name} /> }}
      />
    );

  const turnOnModal = turnedOn && (
    <PluginTurnOnModal plugin={turnedOn} onClose={() => setTurnedOn(null)} />
  );

  // A plugin's skill has the skill page's Overview and Contents, read-only,
  // and the plugin's Install or Uninstall, which acts on the whole plugin.
  if (entry && openSkill)
    return (
      <CustomizePanel
        back={
          <BackLink
            to={pluginHref(pluginId, "skills", panel)}
            label={entry.skill.name}
          />
        }
        icon={skillIcon({ id: openSkill.path, ...openSkill })}
        title={openSkill.name}
        badge={requiredBadge}
        status={
          <>
            <Text as="p" font="secondary-body" color="text-03">
              {builtIn
                ? skillCopy("sourceBuiltIn", { plugin: entry.skill.name })
                : marketplace
                  ? skillCopy("sourceSynced", { plugin: entry.skill.name })
                  : skillCopy("sourceUploaded", { plugin: entry.skill.name })}
            </Text>
            {openSkillChatName !== null && (
              <Text as="p" font="secondary-mono" color="text-03">
                {skillCopy("inChat", {
                  name: `${MENTION_TRIGGER}${openSkillChatName}`,
                })}
              </Text>
            )}
            {entry.skill.can_toggle && (
              <Text as="p" font="secondary-body" color="text-03">
                {skillCopy("installNotice", { plugin: entry.skill.name })}
              </Text>
            )}
          </>
        }
        actions={
          state && (
            <SkillInstallButton
              skill={entry.skill}
              state={state}
              enablement={enablement}
              plugin
            />
          )
        }
        loading={false}
        error={false}
        tabs={[
          {
            value: "overview",
            label: skillPageCopy("tabs.overview"),
            content: (
              <DetailOverview
                description={{ text: openSkill.description }}
                facts={[
                  problemFact(entry.skill, entry.state),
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
                skill={openSkill}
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
      back={<BackLink {...listBack} />}
      icon={skill && skillIcon(skill)}
      title={skill?.name ?? ""}
      badge={requiredBadge}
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
      onTabChange={showTab}
      actions={
        entry &&
        state && (
          <>
            <SkillInstallButton
              skill={entry.skill}
              state={state}
              enablement={enablement}
            />
            {skill && canShareSkill(skill) && (
              <Button
                prominence="secondary"
                icon={SvgShare}
                onClick={() => setSharing(true)}
              >
                {t("actions.share")}
              </Button>
            )}
            {menu.length > 0 && (
              <MoreMenu
                header
                width={60}
                label={t("actions.menu")}
                items={menu}
              />
            )}
          </>
        )
      }
    >
      {skill && canShareSkill(skill) && (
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

"use client";

import {
  canManageSkill,
  canChangeOrganizationAccess,
  canShareSkill,
} from "@/lib/skills/sharing";
import { useEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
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
import { SvgBlocks, SvgShare, SvgTrash, SvgUploadCloud } from "@opal/icons";
import { SvgGitHub } from "@opal/logos";
import { useNavigation, useSearchParams } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import { skillIcon } from "@/sections/customize/skillIcon";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  memberPluginEntries,
  panelShowsSkill,
  pluginSwitch,
  type MemberPluginEntry,
} from "@/lib/plugins/directory";
import { useMarketplaceTitle, usePanel } from "@/lib/customize/hooks";
import {
  adminSkillHref,
  marketplacesHref,
  parsePluginPageTab,
  pluginHref,
  pluginSkillHref,
  pluginsHref,
  skillHref,
  type PluginPagePath,
  type PluginPageTab,
} from "@/lib/customize/paths";
import { usePluginDetail } from "@/lib/plugins/hooks";
import { needsAttention } from "@/lib/plugins/needs";
import type { PluginDetail, PluginSkillSummary } from "@/lib/plugins/types";
import { errorHandlingFetcher } from "@/lib/fetcher";
import {
  useNameInUseCopy,
  useRefreshPluginLists,
  usePluginDelete,
  usePluginEnablement,
} from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import SkillVersionsTab from "@/sections/modals/skills/SkillVersionsTab";
import SkillInstallButton, {
  useRequiredBadge,
} from "@/sections/customize/SkillInstallButton";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import { ConfirmEntityModal } from "@/sections/modals/ConfirmEntityModal";
import UploadPluginFlow from "@/sections/plugins/UploadPluginFlow";
import PluginTurnOnModal from "@/sections/modals/plugins/PluginTurnOnModal";
import PluginNeedList from "@/sections/plugins/PluginNeedList";
import {
  DetailOverview,
  type DetailFact,
} from "@/sections/customize/CustomizeDetailLayout";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import { useSkillAudience } from "@/sections/skills/useSkillAudience";
import MoreMenu from "@/sections/customize/MoreMenu";
import CustomizePanel, {
  type Crumb,
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";

interface PluginTabProps {
  entry: MemberPluginEntry;
}

interface OverviewTabProps extends PluginTabProps {
  plugin: PluginDetail | null;
}

/** Why the user cannot install the plugin, or which plugin keeps the name
 * of one of its skills: the first fact on the plugin's page and on the pages
 * of its skills. */
function usePluginSwitchFact() {
  const switchCopy = useTranslations("plugins.member.detail.switch");
  const nameInUseCopy = useNameInUseCopy();
  return (entry: MemberPluginEntry): DetailFact | null => {
    const { blocked } = pluginSwitch(entry);
    const nameInUse = entry.skill.name_in_use;
    if (blocked)
      return { label: switchCopy("title"), value: switchCopy(blocked) };
    return nameInUse
      ? { label: switchCopy("title"), value: nameInUseCopy(nameInUse) }
      : null;
  };
}

/** The description beside the plugin's facts, with why the switch is
 * disabled or the plugin is off. The tabs count the skills. */
function OverviewTab({ entry, plugin }: OverviewTabProps) {
  const t = useTranslations("plugins.member.detail.overview");
  const skillPageCopy = useTranslations("customize.skillPage.overview");
  const customizeCopy = useTranslations("customize");
  const switchFact = usePluginSwitchFact();
  const audience = useSkillAudience();
  const sections = useTranslations("plugins.member.sections");
  const unusedCopy = useTranslations("plugins.upload.unusedParts");
  const manifest = plugin?.manifest ?? null;
  const author = manifest?.author?.name ?? manifest?.author?.email ?? null;
  const link = manifest?.homepage ?? manifest?.repository ?? null;
  return (
    <DetailOverview
      description={{
        label: skillPageCopy("description"),
        text: entry.description || skillPageCopy("noDescription"),
      }}
      facts={[
        switchFact(entry),
        // The managed card names the marketplace of a synced plugin.
        !entry.marketplace && {
          label: t("location"),
          value: sections(entry.section),
        },
        !!entry.ownerEmail && { label: t("owner"), value: entry.ownerEmail },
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
        !!manifest &&
          manifest.unused_parts.length > 0 && {
            label: t("notUsed"),
            value: manifest.unused_parts
              .map((part) => unusedCopy(part))
              .join(", "),
          },
      ]}
    />
  );
}

interface SkillsTabProps {
  plugin: PluginDetail;
  onOpenSkill: (skill: PluginSkillSummary) => void;
}

function SkillsTab({ plugin, onOpenSkill }: SkillsTabProps) {
  const t = useTranslations("plugins.member.detail.skills");
  return (
    <Section gap={0.25} alignItems="stretch" height="auto">
      {plugin.skills.map((skill) => (
        <LineItemButton
          key={skill.path}
          icon={skillIcon({ id: skill.path, ...skill })}
          title={skill.name}
          titleMaxLines={1}
          description={skill.description}
          descriptionMaxLines={2}
          aria-label={t("readAriaLabel", { name: skill.name })}
          onClick={() => onOpenSkill(skill)}
        />
      ))}
    </Section>
  );
}

interface IntegrationsTabProps {
  plugin: PluginDetail;
  onChanged: () => void;
}

function IntegrationsTab({ plugin, onChanged }: IntegrationsTabProps) {
  const t = useTranslations("plugins.needs");
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Text as="p" font="secondary-body" color="text-03">
        {t("intro")}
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
  const { data, error, isLoading } = useSWR<
    { instructions_markdown: string },
    Error
  >(SWR_KEYS.pluginSkill(pluginId, skill.path), errorHandlingFetcher);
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
        files={[]}
      />
    </Section>
  );
}

interface MemberPluginDetailPageProps {
  pluginId: string;
  /** The page's own URL, when a list other than Plugins opens it. */
  basePath?: PluginPagePath | `/app/customize/skills/${string}`;
}

/** Its links stay in the panel that the page sits in. */
export default function MemberPluginDetailPage({
  pluginId,
  basePath,
}: MemberPluginDetailPageProps) {
  const t = useTranslations("plugins.member.detail");
  const pageCopy = useTranslations("customize.pluginPage");
  const skillCopy = useTranslations("plugins.member.detail.skills");
  const skillPageCopy = useTranslations("customize.skillPage");
  const audience = useSkillAudience();
  const switchFact = usePluginSwitchFact();
  const locale = useLocale();
  const marketplaceTitle = useMarketplaceTitle();
  const navigation = useNavigation();
  const panel = usePanel();
  const searchParams = useSearchParams();
  const base = basePath ?? pluginHref(pluginId, undefined, panel);
  const fromSkills = basePath?.startsWith("/app/customize/skills/") ?? false;
  const listCrumb = useListCrumb(fromSkills ? "skills" : "plugins");
  const { user } = useUser();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_PLUGINS);
  const skills = useUserSkills();
  const entry = memberPluginEntries(
    (skills.data?.customs ?? []).filter((skill) =>
      panelShowsSkill(skill, panel)
    ),
    user?.email ?? null,
    locale
  ).find((candidate) => candidate.id === pluginId);
  const isPlugin = entry?.skill.kind === "plugin";
  const requiredBadge = useRequiredBadge(entry?.skill);
  const detail = usePluginDetail(isPlugin ? pluginId : null);
  const plugin = isPlugin ? (detail.data?.plugin ?? null) : null;
  const refreshLists = useRefreshPluginLists();
  const { mutate } = useSWRConfig();
  const [turnedOn, setTurnedOn] = useState<Skill | null>(null);
  const [sharing, setSharing] = useState(false);
  const deletion = usePluginDelete({ noun: "plugin" });
  const removeModal = useCreateModal();
  const removeCopy = useTranslations("plugins.member.detail.remove");
  const enablement = usePluginEnablement(skills.refresh, (updated) => {
    if (isPlugin) {
      void detail.refresh();
      void mutate(SWR_KEYS.integrations);
    }
    if (needsAttention(updated.plugin?.needs ?? [])) setTurnedOn(updated);
  });
  const loading =
    skills.isLoading || (isPlugin && plugin === null && !detail.error);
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
  const canEdit = skill !== undefined && canManageSkill(skill);
  const skillCount = plugin?.skills.length ?? 0;
  const needCount = plugin?.needs.length ?? 0;
  async function refresh(): Promise<void> {
    await Promise.all([skills.refresh(), isPlugin ? detail.refresh() : null]);
  }

  const tabs: DetailTab<PluginPageTab>[] | null = entry
    ? [
        {
          value: "overview",
          label: t("tabs.overview"),
          content: <OverviewTab entry={entry} plugin={plugin} />,
        },
        ...(plugin && skillCount > 0
          ? [
              {
                value: "skills" as const,
                label: pageCopy("tabs.skills", { count: skillCount }),
                content: (
                  <SkillsTab
                    plugin={plugin}
                    onOpenSkill={(target) =>
                      navigation.go(pluginSkillHref(base, target.path))
                    }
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
                    plugin={plugin}
                    onChanged={() => {
                      void detail.refresh();
                      refreshLists();
                    }}
                  />
                ),
              },
            ]
          : []),
        ...(skill && canEdit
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
                    onChanged={() => void refresh()}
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

  const menu: DropdownMenuItem[] = [
    // GitHub holds a synced plugin's files: an upload would make another plugin.
    ...(canEdit && isPlugin && !skill.content_locked
      ? [
          {
            kind: "action" as const,
            id: "upload",
            icon: SvgUploadCloud,
            title: t("actions.uploadVersion"),
            onSelect: () => navigation.go(`${base}?upload=`),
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

  // Plugins > marketplace > plugin: a synced plugin sits under its
  // marketplace. Opened from the Skills list, it sits under Skills.
  const marketplace = entry?.marketplace;
  const pluginTrail: Crumb[] = [
    listCrumb,
    ...(marketplace && !fromSkills
      ? [
          {
            label: marketplaceTitle(marketplace),
            icon: SvgGitHub,
            onClick: () =>
              navigation.go(marketplacesHref(panel, marketplace.id)),
          },
        ]
      : []),
  ];
  const pluginCrumb = (target: typeof base): Crumb => ({
    label: entry?.name ?? t("title"),
    icon: entry ? skillIcon(entry.skill) : SvgBlocks,
    onClick: () => navigation.go(target),
  });

  // A new version uploads on its own page, under plugin > Upload.
  if (entry && canEdit && searchParams.has("upload"))
    return (
      <UploadPluginFlow
        pluginId={pluginId}
        onClose={() => navigation.go(base)}
        page={{
          trail: [...pluginTrail, pluginCrumb(base)],
          label: t("actions.uploadVersion"),
          icon: SvgUploadCloud,
        }}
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
        trail={[...pluginTrail, pluginCrumb(`${base}?tab=skills`)]}
        current={{ label: openSkill.name, kind: skillCopy("kind") }}
        icon={skillIcon({ id: openSkill.path, ...openSkill })}
        title={openSkill.name}
        badge={requiredBadge}
        status={
          <>
            <Text as="p" font="secondary-body" color="text-03">
              {entry.marketplace
                ? skillCopy("sourceSynced", { plugin: entry.name })
                : skillCopy("sourceUploaded", { plugin: entry.name })}
            </Text>
            {entry.skill.can_toggle && (
              <Text as="p" font="secondary-body" color="text-03">
                {skillCopy("installNotice", { plugin: entry.name })}
              </Text>
            )}
          </>
        }
        actions={
          <SkillInstallButton skill={entry.skill} enablement={enablement} />
        }
        loading={false}
        error={false}
        tabs={[
          {
            value: "overview",
            label: skillPageCopy("tabs.overview"),
            content: (
              <DetailOverview
                description={{
                  label: skillPageCopy("overview.description"),
                  text:
                    openSkill.description ||
                    skillPageCopy("overview.noDescription"),
                }}
                facts={[switchFact(entry), ...audience.facts(entry.skill)]}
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
                  entry.marketplace
                    ? skillCopy("editSynced", {
                        repository:
                          entry.marketplace.repository ??
                          entry.marketplace.name,
                      })
                    : skillCopy("editUploaded", { plugin: entry.name })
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
      trail={pluginTrail}
      icon={entry ? skillIcon(entry.skill) : SvgBlocks}
      title={entry?.name ?? t("title")}
      badge={requiredBadge}
      loading={loading || skillOnlyId !== undefined}
      error={
        loading
          ? false
          : skills.error || detail.error
            ? t("loadFailed")
            : entry
              ? false
              : t("notFound")
      }
      tabs={tabs}
      tab={tab}
      onTabChange={(next) =>
        navigation.go(next === "overview" ? base : `${base}?tab=${next}`, {
          replace: true,
          scroll: false,
        })
      }
      actions={
        entry && (
          <>
            <SkillInstallButton skill={entry.skill} enablement={enablement} />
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
              <MoreMenu header label={t("actions.menu")} items={menu} />
            )}
          </>
        )
      }
    >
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

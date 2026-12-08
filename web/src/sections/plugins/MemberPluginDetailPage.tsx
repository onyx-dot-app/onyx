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
import { Section, type SettingsTrailItem } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgShare, SvgTrash, SvgUploadCloud } from "@opal/icons";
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
import { usePanel } from "@/lib/customize/hooks";
import {
  adminSkillHref,
  parsePluginPageTab,
  pluginHref,
  pluginSkillHref,
  pluginsHref,
  skillHref,
  type PluginPageTab,
} from "@/lib/customize/paths";
import { usePluginDetail } from "@/lib/plugins/hooks";
import { needsAttention } from "@/lib/plugins/needs";
import type { PluginDetail, PluginSkillSummary } from "@/lib/plugins/types";
import { errorHandlingFetcher } from "@/lib/fetcher";
import {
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
import { pluginUnsupported } from "@/lib/plugins/support";
import PluginHookList from "@/sections/plugins/PluginHookList";
import PluginNeedList from "@/sections/plugins/PluginNeedList";
import {
  DetailOverview,
  type DetailFact,
} from "@/sections/customize/CustomizeDetailLayout";
import SkillContentsTab from "@/sections/customize/SkillContentsTab";
import { useSkillAudience } from "@/sections/skills/useSkillAudience";
import MoreMenu from "@/sections/customize/MoreMenu";
import CustomizePanel, {
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";

interface PluginTabProps {
  entry: MemberPluginEntry;
}

interface OverviewTabProps extends PluginTabProps {
  plugin: PluginDetail | null;
}

/** Why the user cannot install the plugin: the first fact on the plugin's
 * page and on the pages of its skills. */
function usePluginSwitchFact() {
  const switchCopy = useTranslations("plugins.member.detail.switch");
  return (entry: MemberPluginEntry): DetailFact | null => {
    const { blocked } = pluginSwitch(entry);
    return blocked
      ? { label: switchCopy("title"), value: switchCopy(blocked) }
      : null;
  };
}

/** The description beside the plugin's facts, with why the switch is
 * disabled or the plugin is off. The tabs count the skills. */
function OverviewTab({ entry, plugin }: OverviewTabProps) {
  const t = useTranslations("plugins.member.detail.overview");
  const customizeCopy = useTranslations("customize");
  const switchFact = usePluginSwitchFact();
  const audience = useSkillAudience();
  const unusedCopy = useTranslations("plugins.upload.unusedParts");
  const manifest = plugin?.manifest ?? null;
  const author = manifest?.author?.name ?? manifest?.author?.email ?? null;
  const link = manifest?.homepage ?? manifest?.repository ?? null;
  const unsupported = plugin ? pluginUnsupported(plugin) : null;
  const notUsed = unsupported
    ? [
        ...unsupported.parts.map((part) => unusedCopy(part)),
        ...(unsupported.localServers > 0
          ? [t("localServers", { count: unsupported.localServers })]
          : []),
        ...(unsupported.skippedHooks > 0
          ? [t("skippedHooks", { count: unsupported.skippedHooks })]
          : []),
      ]
    : [];
  return (
    <DetailOverview
      description={{ text: entry.description }}
      facts={[
        switchFact(entry),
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
        notUsed.length > 0 && {
          label: t("notUsed"),
          value: notUsed.join(", "),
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
        files={null}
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
  const switchFact = usePluginSwitchFact();
  const locale = useLocale();
  const detailCopy = useTranslations("customize.detail");
  const navigation = useNavigation();
  const panel = usePanel();
  const searchParams = useSearchParams();
  const base = pluginHref(pluginId, undefined, panel);
  const listCrumb = useListCrumb("plugins");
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
  // The list holds the plugin's skills and needs, so the tabs and a skill's
  // page show at once; the detail refreshes them.
  const plugin = isPlugin
    ? (detail.data?.plugin ?? entry?.skill.plugin ?? null)
    : null;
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
  const canEdit = skill !== undefined && canManageSkill(skill);
  const skillCount = plugin?.skills.length ?? 0;
  const needCount = plugin?.needs.length ?? 0;
  const hookCount = plugin?.hooks.length ?? 0;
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
        ...(plugin && hookCount > 0
          ? [
              {
                value: "hooks" as const,
                label: pageCopy("tabs.hooks", { count: hookCount }),
                content: <HooksTab plugin={plugin} />,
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

  // Plugins > plugin > skill, from every entry point. The marketplace is a
  // fact on the Overview.
  const pluginTrail: SettingsTrailItem[] = [listCrumb];
  const pluginCrumb = (target: string): SettingsTrailItem => ({
    label: entry?.name ?? "",
    href: target,
  });

  // A new version uploads on its own page, after the plugin in the trail.
  if (entry && canEdit && searchParams.has("upload"))
    return (
      <UploadPluginFlow
        pluginId={pluginId}
        onClose={() => navigation.go(base)}
        page={{ trail: [...pluginTrail, pluginCrumb(base)] }}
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
          <SkillInstallButton
            skill={entry.skill}
            enablement={enablement}
            plugin
          />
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
      title={entry?.name ?? ""}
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

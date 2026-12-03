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
  Card,
  Dropdown,
  LineItemButton,
  MessageCard,
  Text,
  useCreateModal,
  type DropdownMenuItem,
} from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import {
  SvgBlocks,
  SvgMoreHorizontal,
  SvgShare,
  SvgTrash,
  SvgUploadCloud,
} from "@opal/icons";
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
import { usePanel } from "@/lib/customize/hooks";
import {
  adminSkillHref,
  marketplacesHref,
  parsePluginPageTab,
  pluginHref,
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
import { SkillInstructionsPanel } from "@/sections/modals/SkillPreviewModal";
import UploadPluginFlow from "@/sections/plugins/UploadPluginFlow";
import PluginTurnOnModal from "@/sections/modals/plugins/PluginTurnOnModal";
import PluginNeedList from "@/sections/plugins/PluginNeedList";
import CustomizeDetailLayout, {
  DetailOverview,
  type DetailTab,
} from "@/sections/customize/CustomizeDetailLayout";
import type { Crumb } from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";

interface PluginTabProps {
  entry: MemberPluginEntry;
}

interface OverviewTabProps extends PluginTabProps {
  plugin: PluginDetail | null;
}

/** The header shows the description and the switch, and the tabs count the
 * skills, so the overview lists only the other facts, and why the switch is
 * disabled or the plugin is off. */
function OverviewTab({ entry, plugin }: OverviewTabProps) {
  const t = useTranslations("plugins.member.detail.overview");
  const switchCopy = useTranslations("plugins.member.detail.switch");
  const customizeCopy = useTranslations("customize");
  const nameInUseCopy = useNameInUseCopy();
  const { blocked } = pluginSwitch(entry);
  const nameInUse = entry.skill.name_in_use;
  const sections = useTranslations("plugins.member.sections");
  const unusedCopy = useTranslations("plugins.upload.unusedParts");
  const manifest = plugin?.manifest ?? null;
  const author = manifest?.author?.name ?? manifest?.author?.email ?? null;
  const link = manifest?.homepage ?? manifest?.repository ?? null;
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <DetailOverview
        facts={[
          ...(blocked
            ? [{ label: switchCopy("title"), value: switchCopy(blocked) }]
            : nameInUse
              ? [
                  {
                    label: switchCopy("title"),
                    value: nameInUseCopy(nameInUse),
                  },
                ]
              : []),
          // The managed card names the marketplace of a synced plugin.
          ...(entry.marketplace
            ? []
            : [{ label: t("location"), value: sections(entry.section) }]),
          ...(entry.ownerEmail
            ? [{ label: t("owner"), value: entry.ownerEmail }]
            : []),
          ...(entry.skill.needed_count > 0
            ? [
                {
                  label: customizeCopy("tabs.integrations"),
                  value: customizeCopy("plugins.integrations", {
                    available: entry.skill.available_count,
                    needed: entry.skill.needed_count,
                  }),
                },
              ]
            : []),
          ...(manifest?.version
            ? [{ label: t("version"), value: manifest.version }]
            : []),
          ...(author ? [{ label: t("author"), value: author }] : []),
          ...(link
            ? [{ label: t("homepage"), value: link, mono: true, oneLine: true }]
            : []),
          ...(manifest?.license
            ? [{ label: t("license"), value: manifest.license }]
            : []),
          ...(manifest && manifest.unused_parts.length > 0
            ? [
                {
                  label: t("notUsed"),
                  value: manifest.unused_parts
                    .map((part) => unusedCopy(part))
                    .join(", "),
                },
              ]
            : []),
        ]}
      />
    </Section>
  );
}

interface SkillsTabProps extends OverviewTabProps {
  onOpenSkill: (skill: PluginSkillSummary) => void;
}

function SkillsTab({ entry, plugin, onOpenSkill }: SkillsTabProps) {
  const t = useTranslations("plugins.member.detail.skills");
  if (plugin)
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
  const { skill } = entry;
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Card padding={4}>
        <Content
          title={skill.name}
          description={skill.description}
          badge={
            skill.is_valid === false
              ? { title: t("invalid"), color: "error" }
              : !skill.enabled
                ? { title: t("off") }
                : undefined
          }
        />
      </Card>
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

interface PluginSkillInstructionsProps {
  pluginId: string;
  skill: PluginSkillSummary;
  /** Why the skill cannot be edited here. */
  editDisabledReason: string;
}

function PluginSkillInstructions({
  pluginId,
  skill,
  editDisabledReason,
}: PluginSkillInstructionsProps) {
  const t = useTranslations("plugins.member.detail.skills");
  const { data, error, isLoading } = useSWR<
    { instructions_markdown: string },
    Error
  >(SWR_KEYS.pluginSkill(pluginId, skill.path), errorHandlingFetcher);
  if (isLoading) return <IconLoader />;
  if (error || !data)
    return <MessageCard variant="error" title={t("readFailed")} />;
  return (
    <SkillInstructionsPanel
      instructionsMarkdown={data.instructions_markdown || t("noInstructions")}
      frontmatter={{ name: skill.name, description: skill.description }}
      editDisabledReason={editDisabledReason}
    />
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
  const locale = useLocale();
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
  const skillCount = plugin ? plugin.skills.length : entry ? 1 : 0;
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
        ...(skillCount > 0
          ? [
              {
                value: "skills" as const,
                label: pageCopy("tabs.skills", { count: skillCount }),
                content: (
                  <SkillsTab
                    entry={entry}
                    plugin={plugin}
                    onOpenSkill={(target) =>
                      navigation.go(
                        `${base}?skill=${encodeURIComponent(target.path)}`
                      )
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

  const requested = parsePluginPageTab(searchParams.get("tab"));
  const tab = tabs?.some((item) => item.value === requested)
    ? requested
    : "overview";
  const openSkillPath = searchParams.get("skill");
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
            label: marketplace.name,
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

  if (entry && openSkill)
    return (
      <CustomizeDetailLayout
        trail={[...pluginTrail, pluginCrumb(`${base}?tab=skills`)]}
        current={{ label: openSkill.name, kind: skillCopy("kind") }}
        icon={skillIcon({ id: openSkill.path, ...openSkill })}
        title={openSkill.name}
        description={openSkill.description}
        tags={
          <Text as="p" font="secondary-body" color="text-03">
            {entry.marketplace
              ? skillCopy("sourceSynced", { plugin: entry.name })
              : skillCopy("sourceUploaded", { plugin: entry.name })}
          </Text>
        }
        loading={false}
        error={false}
        tabs={null}
        tab="overview"
        onTabChange={() => undefined}
      >
        <PluginSkillInstructions
          pluginId={pluginId}
          skill={openSkill}
          editDisabledReason={
            entry.marketplace
              ? skillCopy("editSynced", {
                  repository:
                    entry.marketplace.repository ?? entry.marketplace.name,
                })
              : skillCopy("editUploaded", { plugin: entry.name })
          }
        />
      </CustomizeDetailLayout>
    );

  return (
    <CustomizeDetailLayout
      trail={pluginTrail}
      icon={entry ? skillIcon(entry.skill) : SvgBlocks}
      title={entry?.name ?? t("title")}
      description={entry?.description ?? undefined}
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
        entry
          ? [
              <SkillInstallButton
                key="install"
                skill={entry.skill}
                enablement={enablement}
              />,
              ...(skill && canShareSkill(skill)
                ? [
                    <Button
                      key="share"
                      prominence="secondary"
                      icon={SvgShare}
                      onClick={() => setSharing(true)}
                    >
                      {t("actions.share")}
                    </Button>,
                  ]
                : []),
              ...(menu.length > 0
                ? [
                    <Dropdown key="menu" align="end" width={40}>
                      <Dropdown.Trigger asChild>
                        <Button
                          prominence="tertiary"
                          icon={SvgMoreHorizontal}
                          aria-label={t("actions.menu")}
                          tooltip={t("actions.menu")}
                        />
                      </Dropdown.Trigger>
                      <Dropdown.Data label={t("actions.menu")} items={menu} />
                    </Dropdown>,
                  ]
                : []),
            ]
          : undefined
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
      {turnedOn && (
        <PluginTurnOnModal
          plugin={turnedOn}
          onClose={() => setTurnedOn(null)}
        />
      )}
    </CustomizeDetailLayout>
  );
}

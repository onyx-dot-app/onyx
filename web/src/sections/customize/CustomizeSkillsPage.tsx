"use client";

import { useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import { SvgPlus } from "@opal/icons";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import {
  newSkillHref,
  pluginSkillHref,
  skillHref,
} from "@/lib/customize/paths";
import {
  SKILL_GROUPS,
  groupSkills,
  visibleSkills,
  type SkillGroup,
  type SkillListItem,
} from "@/lib/customize/skills";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  useChatBuiltInSkillIds,
  useNameInUseCopy,
  usePluginEnablement,
  useRefreshPluginLists,
} from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";
import { needsAttention } from "@/lib/plugins/needs";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import CustomizeSkillPage from "@/sections/customize/CustomizeSkillPage";
import SkillCreatePages from "@/sections/customize/SkillCreatePages";
import MemberPluginDetailPage from "@/sections/plugins/MemberPluginDetailPage";
import AddSkillMenu from "@/sections/customize/AddSkillMenu";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  type CatalogCard,
  type CatalogGroup,
} from "@/sections/customize/CustomizeList";
import { skillIcon } from "@/sections/customize/skillIcon";
import SkillPreviewModal from "@/sections/modals/SkillPreviewModal";
import PluginTurnOnModal from "@/sections/modals/plugins/PluginTurnOnModal";
import SkillReviewRequests from "@/sections/skills/SkillReviewRequests";

const CATALOG_GROUPS: SkillGroup[] = [
  "shared",
  ...SKILL_GROUPS.filter(
    (group) => group !== "shared" && group !== "organization"
  ),
];

function catalogGroup(group: SkillGroup): SkillGroup {
  return group === "organization" ? "shared" : group;
}

export default function CustomizeSkillsPage() {
  const t = useTranslations("customize.skills");
  const skillCopy = useTranslations("skills");
  const locale = useLocale();
  const navigation = useNavigation();
  const params = useParams<{ id?: string }>();
  const openId = params.id;
  const pathname = usePathname();
  const creating = pathname.endsWith("/new");
  const { user, isAdmin } = useUser();
  const revalidate = useRefreshPluginLists();
  const nameInUseCopy = useNameInUseCopy();
  const { isGlobalHolder: canManageOrgSkills } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  const { data, error, isLoading, refresh } = useUserSkills();
  const [query, setQuery] = useState("");
  const [preview, setPreview] = useState<Skill | null>(null);

  const chatBuiltInIds = useChatBuiltInSkillIds();
  const all = data ? visibleSkills(data, chatBuiltInIds) : [];
  const [turnedOn, setTurnedOn] = useState<Skill | null>(null);
  const enablement = usePluginEnablement(refresh, (skill) => {
    if (needsAttention(skill.plugin?.needs ?? [])) setTurnedOn(skill);
  });
  const groupTitle = (group: SkillGroup) => t(`groups.${group}`);
  // Installed skills, and the ones to add, recomputed only when they change.
  const userId = user?.id ?? null;
  const [groups, notInstalled] = useMemo(() => {
    if (!data) return [null, null];
    const options = { userId, chatBuiltInIds, query, locale };
    return [
      groupSkills(data, { ...options, status: "on" }),
      groupSkills(data, { ...options, status: "off" }),
    ];
  }, [data, userId, chatBuiltInIds, query, locale]);
  const catalogCopy = useTranslations("customize.catalog");
  function marketplaceSource(skill: Skill): string {
    return skill.marketplace
      ? t("source.marketplace", {
          name: skill.marketplace.name,
          scope: skill.marketplace.personal ? "personal" : "company",
        })
      : t("groups.marketplace");
  }
  function skillCard(skill: Skill, group: SkillGroup): CatalogCard {
    return {
      id: skill.id,
      icon: skillIcon(skill),
      title: skill.name,
      // A skill that does not load says which skill keeps its name; two
      // marketplaces can hold a skill of one name.
      description: skill.name_in_use
        ? nameInUseCopy(skill.name_in_use)
        : group === "marketplace"
          ? t("subtitle", {
              source: marketplaceSource(skill),
              description: skill.description,
            })
          : skill.description,
      label: t("open", { name: skill.name }),
      onOpen: () => open(skill),
    };
  }
  function pluginSkillCard(
    item: Extract<SkillListItem, { type: "pluginSkill" }>,
    withPlugin: boolean
  ): CatalogCard {
    return {
      id: `${item.plugin.id}/${item.entry.path}`,
      icon: skillIcon({ id: item.entry.path, ...item.entry }),
      title: item.entry.name,
      // In the catalog, the card names the plugin that Install adds.
      description: withPlugin
        ? t("subtitle", {
            source: t("source.plugin", { name: item.plugin.name }),
            description: item.entry.description,
          })
        : item.entry.description,
      label: t("open", { name: item.entry.name }),
      onOpen: () =>
        navigation.go(pluginSkillHref(item.plugin.id, item.entry.path)),
    };
  }
  const installed: CatalogGroup[] = SKILL_GROUPS.map((group) => ({
    title: groupTitle(group),
    items: (groups?.[group] ?? []).map(
      (item): CatalogCard =>
        item.type === "skill"
          ? skillCard(item.skill, group)
          : pluginSkillCard(item, false)
    ),
  }));
  // Organization-wide and shared skills are both "Shared with you", the
  // first source after All.
  const available: CatalogGroup[] = CATALOG_GROUPS.map((source) => ({
    title: groupTitle(source),
    items: SKILL_GROUPS.filter((group) => catalogGroup(group) === source)
      .flatMap((group) => notInstalled?.[group] ?? [])
      .map((item): CatalogCard => {
        // A plugin's skill installs the whole plugin.
        const target = item.type === "skill" ? item.skill : item.plugin;
        return {
          ...(item.type === "skill"
            ? skillCard(item.skill, source)
            : pluginSkillCard(item, true)),
          add: {
            label: catalogCopy("install", { name: target.name }),
            disabled: !target.can_toggle || enablement.isPending(target.id),
            onClick: () => void enablement.setEnabled(target, true),
          },
        };
      }),
  }));
  const installedCount = installed.reduce((n, g) => n + g.items.length, 0);

  const openKind = data?.customs.find((skill) => skill.id === openId)?.kind;

  function open(skill: Skill): void {
    if (skill.source === "builtin") setPreview(skill);
    else navigation.go(skillHref(skill.id));
  }

  const modals = (
    <>
      {turnedOn && (
        <PluginTurnOnModal
          plugin={turnedOn}
          onClose={() => setTurnedOn(null)}
        />
      )}
      <SkillPreviewModal
        open={preview !== null}
        skillId={preview?.id ?? null}
        fallbackTitle={preview?.name}
        unavailableReason={
          preview && preview.source === "builtin" && !preview.is_available
            ? (preview.unavailable_reason ??
              skillCopy("page.preview.unavailableFallback"))
            : null
        }
        onClose={() => setPreview(null)}
      />
    </>
  );

  // A skill, a plugin's skill, the create pages and the installed list are
  // subpages in place of the catalog.
  if (creating) return <SkillCreatePages onImported={revalidate} />;
  if (openId && openKind === "plugin")
    return (
      <MemberPluginDetailPage
        key={openId}
        pluginId={openId}
        basePath={skillHref(openId)}
      />
    );
  // The skill page also shows the loading and not-found states.
  if (openId) return <CustomizeSkillPage key={openId} skillId={openId} />;

  // The installed skills are in the sidebar and one click away; the page is
  // the catalog of the ones to install.
  return (
    <CustomizeCatalog
      tab="skills"
      query={query}
      onQueryChange={setQuery}
      available={available}
      installed={installed}
      adminLink={isAdmin}
      controls={<AddSkillMenu />}
      loading={isLoading}
      error={error ? t("loadFailed") : false}
      empty={
        installedCount === 0 || query.trim() ? (
          <CustomizeEmpty
            illustration={SvgNoResult}
            title={all.length > 0 ? t("noMatches.title") : t("empty.title")}
            description={
              all.length > 0
                ? t("noMatches.description")
                : t("empty.description")
            }
            action={
              all.length > 0 ? (
                <Button prominence="secondary" onClick={() => setQuery("")}>
                  {t("noMatches.clear")}
                </Button>
              ) : (
                <Button
                  icon={SvgPlus}
                  onClick={() => navigation.go(newSkillHref())}
                >
                  {t("add.create")}
                </Button>
              )
            }
          />
        ) : (
          <Text as="p" font="main-ui-body" color="text-03">
            {t("available.none")}
          </Text>
        )
      }
    >
      {canManageOrgSkills && !isAdmin && (
        <SkillReviewRequests onReviewed={revalidate} />
      )}
      {modals}
    </CustomizeCatalog>
  );
}

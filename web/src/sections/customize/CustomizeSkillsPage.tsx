"use client";

import { useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Button,
  MessageCard,
  useCreateModal,
  type DropdownMenuItem,
} from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import {
  SvgOrganization,
  SvgPackage,
  SvgPlug,
  SvgPlus,
  SvgSettings,
  SvgShare,
  SvgTrash,
  SvgXCircle,
} from "@opal/icons";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import {
  usePluginEntries,
  useSkillManageLinks,
  useSkillName,
} from "@/lib/customize/hooks";
import { searchItems } from "@/lib/customize/catalog";
import {
  customizeTabHref,
  newSkillHref,
  pluginHref,
  pluginSkillHref,
  skillHref,
} from "@/lib/customize/paths";
import { placeItem } from "@/lib/customize/placement";
import {
  listSkills,
  skillSearchText,
  type SkillListItem,
} from "@/lib/customize/skills";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  useChatBuiltInSkillIds,
  usePluginDelete,
  usePluginEnablement,
  useRefreshPluginLists,
} from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import CustomizeSkillPage from "@/sections/customize/CustomizeSkillPage";
import SkillCreatePages from "@/sections/customize/SkillCreatePages";
import AddSkillMenu from "@/sections/customize/AddSkillMenu";
import {
  CustomizeEmpty,
  CustomizeCatalog,
  InstallControl,
  useCatalogQuery,
  type CatalogCard,
  type PlacedCard,
} from "@/sections/customize/CustomizeList";
import MoreMenu from "@/sections/customize/MoreMenu";
import { skillIcon } from "@/sections/customize/skillIcon";
import { ConfirmEntityModal } from "@/sections/modals/ConfirmEntityModal";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import SkillReviewRequests from "@/sections/skills/SkillReviewRequests";
import { useCanCreatePlugins } from "@/lib/plugins/hooks";

/** The Skills tab: Your skills, From your organization and From Onyx, the
 * section pages (`?section=`), and in place of the list a skill's page or
 * the create pages, from the path. */
export default function CustomizeSkillsPage() {
  const t = useTranslations("customize.skills");
  const catalogCopy = useTranslations("customize.catalog");
  const placementCopy = useTranslations("customize.catalog.placement");
  const skillCopy = useTranslations("skills");
  const locale = useLocale();
  const navigation = useNavigation();
  const params = useParams<{ id?: string }>();
  const openId = params.id;
  const pathname = usePathname();
  const creating = pathname.endsWith("/new");
  const { isAdmin } = useUser();
  const revalidate = useRefreshPluginLists();
  const { isGlobalHolder: canManageOrgSkills } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  const canCreate = useCanCreatePlugins();
  const { data, error, isLoading, refresh } = useUserSkills();
  const [query, setQuery] = useCatalogQuery("skills");
  const chatBuiltInIds = useChatBuiltInSkillIds();
  const skillName = useSkillName();
  const { entries: pluginEntries } = usePluginEntries("customize");
  const enablement = usePluginEnablement(refresh);
  const deletion = usePluginDelete({ noun: "skill" });
  const manageLinks = useSkillManageLinks();
  // The share dialog of a row, as Share or as Move or Request for
  // organization.
  const [sharing, setSharing] = useState<{
    skill: Skill;
    toOrganization: boolean;
  } | null>(null);
  const [deleting, setDeleting] = useState<Skill | null>(null);
  const deleteModal = useCreateModal();
  // Listed only when the skills change; the search filters them.
  const items = useMemo(
    () => (data ? listSkills(data, chatBuiltInIds, skillName, locale) : []),
    [data, chatBuiltInIds, skillName, locale]
  );
  const searching = query.trim() !== "";
  const search = (list: readonly SkillListItem[]) =>
    searchItems(list, query, locale, skillSearchText);
  // The plugins to add that have a matching skill; the search points to
  // them on Plugins.
  const pluginMatches = searching
    ? pluginEntries.filter(
        ({ skill: plugin, state }) =>
          state === "install" &&
          search(
            (plugin.plugin?.skills ?? []).map((entry) => ({
              type: "pluginSkill" as const,
              plugin,
              entry,
              state,
              name: entry.name,
            }))
          ).length > 0
      ).length
    : 0;

  // A skill and the create pages are subpages in place of the list. The
  // skill page sends a plugin to Plugins.
  if (creating) return <SkillCreatePages onImported={revalidate} />;
  if (openId) return <CustomizeSkillPage key={openId} skillId={openId} />;

  function placedSkill(skill: Skill, name: string): PlacedCard | null {
    // An in-flight add or remove moves the row at once.
    const shown = { ...skill, enabled: enablement.enabledOf(skill) };
    const placement = placeItem({ kind: "skill", skill: shown });
    if (!placement) return null;
    const links = manageLinks(skill, placement);
    const own = placement.source.kind === "you";
    const menu: DropdownMenuItem[] = [
      ...(own && !skill.marketplace?.personal
        ? [
            {
              kind: "action" as const,
              id: "share",
              icon: SvgShare,
              title: placementCopy("actions.share"),
              onSelect: () => setSharing({ skill, toOrganization: false }),
            },
          ]
        : []),
      ...(links.moveLabel
        ? [
            {
              kind: "action" as const,
              id: "move",
              icon: SvgOrganization,
              title: links.moveLabel,
              onSelect: () => setSharing({ skill, toOrganization: true }),
            },
          ]
        : []),
      ...(links.admin
        ? [
            {
              kind: "action" as const,
              id: "admin",
              icon: SvgSettings,
              title: links.admin.label,
              onSelect: () => links.admin && navigation.go(links.admin.href),
            },
          ]
        : []),
      ...(links.marketplace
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
      ...(placement.removable
        ? [
            {
              kind: "action" as const,
              id: "remove",
              icon: SvgXCircle,
              title: placementCopy("actions.disable"),
              disabled: enablement.isPending(skill.id),
              onSelect: () => void enablement.setEnabled(skill, false),
            },
          ]
        : []),
      // A Required item cannot be turned off: the item says why.
      ...(placement.notes.some((note) => note.kind === "required")
        ? [
            {
              kind: "action" as const,
              id: "required",
              icon: SvgXCircle,
              title: placementCopy("actions.disable"),
              disabled: true,
              tooltip: placementCopy("requiredByOrganization", {
                kind: "skill",
              }),
              onSelect: () => undefined,
            },
          ]
        : []),
      // Only a Personal skill can be deleted here; Admin deletes the
      // organization's.
      ...(own
        ? [
            {
              kind: "action" as const,
              id: "delete",
              icon: SvgTrash,
              title: placementCopy("actions.delete"),
              danger: true,
              onSelect: () => {
                setDeleting(skill);
                deleteModal.toggle(true);
              },
            },
          ]
        : []),
    ];
    return {
      placement,
      card: {
        id: skill.id,
        icon: skillIcon(skill),
        title: name,
        description: skill.description,
        href: skillHref(skill.id),
        control: (
          <InstallControl
            id={skill.id}
            name={name}
            verb="add"
            placement={placement}
            onPrimary={
              placement.primary === "add"
                ? () => void enablement.setEnabled(skill, true)
                : undefined
            }
            menu={menu}
            disabled={enablement.isPending(skill.id)}
          />
        ),
      },
    };
  }

  const matches = search(items);
  // The rows are the standalone skills. A skill inside a plugin, also one
  // of Onyx's, shows on its plugin's page.
  const rows = matches.flatMap((item): PlacedCard[] => {
    if (item.type !== "skill") return [];
    const placed = placedSkill(item.skill, item.name);
    return placed ? [placed] : [];
  });
  // A search also finds the skills inside the user's plugins, which open on
  // their plugin's page.
  const partOf = matches.flatMap((item): CatalogCard[] => {
    if (item.type !== "pluginSkill") return [];
    const plugin = item.plugin;
    const href = pluginHref(plugin.id);
    return [
      {
        id: `${plugin.id}/${item.entry.path}`,
        icon: skillIcon({ id: item.entry.path, ...item.entry }),
        title: item.name,
        description: item.entry.description,
        note: placementCopy("partOf", { plugin: plugin.name }),
        href: pluginSkillHref(href, item.entry.path),
        control: (
          <MoreMenu
            label={catalogCopy("state.menuLabel", { name: item.name })}
            items={[
              {
                kind: "action",
                id: "plugin",
                icon: SvgPlug,
                // A plugin the user cannot add or remove is theirs to view
                // only.
                title: placementCopy(
                  plugin.can_toggle ? "links.managePlugin" : "links.viewPlugin"
                ),
                onSelect: () => navigation.go(href),
              },
            ]}
          />
        ),
      },
    ];
  });

  return (
    <CustomizeCatalog
      tab="skills"
      query={query}
      onQueryChange={setQuery}
      rows={rows}
      marketplaces={items.flatMap((item) =>
        item.type === "skill" && item.skill.marketplace
          ? [item.skill.marketplace]
          : []
      )}
      searchRows={partOf}
      empty={items.length === 0}
      emptyState={
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={t("empty.title")}
          description={t("empty.description")}
          action={
            canCreate && (
              <Button
                icon={SvgPlus}
                onClick={() => navigation.go(newSkillHref())}
              >
                {t("add.create")}
              </Button>
            )
          }
        />
      }
      searchHint={
        pluginMatches > 0 && (
          <MessageCard
            variant="info"
            title={catalogCopy("pluginMatches", { count: pluginMatches })}
            rightChildren={
              <Button
                size="sm"
                prominence="secondary"
                {...navigation.linkTo(
                  `${customizeTabHref("plugins")}?${new URLSearchParams([["q", query.trim()]])}`
                )}
              >
                {catalogCopy("viewPlugins")}
              </Button>
            }
          />
        )
      }
      adminLink={isAdmin}
      controls={canCreate && <AddSkillMenu />}
      loading={isLoading}
      error={error ? t("loadFailed") : false}
    >
      {canManageOrgSkills && !isAdmin && (
        <SkillReviewRequests onReviewed={revalidate} />
      )}
      {sharing && (
        <ShareSkillModal
          mode="edit"
          skillId={sharing.skill.id}
          fallbackTitle={sharing.skill.name}
          toOrganization={sharing.toOrganization}
          open
          onClose={() => setSharing(null)}
          onSaved={() => void revalidate()}
        />
      )}
      <deleteModal.Provider>
        {deleting && (
          <ConfirmEntityModal
            danger
            entityType={skillCopy("editor.deleteModal.entityType")}
            entityName={deleting.name}
            additionalDetails={skillCopy("editor.delete.description")}
            actionButtonText={skillCopy(
              deletion.deleting
                ? "editor.deleteModal.pendingLabel"
                : "editor.deleteModal.label"
            )}
            onClose={() => {
              if (!deletion.deleting) deleteModal.toggle(false);
            }}
            onSubmit={() =>
              void deletion.remove(deleting).then((deleted) => {
                if (deleted) deleteModal.toggle(false);
              })
            }
          />
        )}
      </deleteModal.Provider>
    </CustomizeCatalog>
  );
}

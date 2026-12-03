"use client";

import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import { IconLoader } from "@opal/loaders";
import { useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, MessageCard, Dropdown } from "@opal/components";
import { IllustrationContent, Section, toast } from "@opal/layouts";
import SvgNoResult from "@opal/illustrations/no-result";
import { SvgEdit, SvgPlus, SvgUploadCloud } from "@opal/icons";
import { usePluginBulkActions } from "@/sections/skills/usePluginBulkActions";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import useOnMount from "@/hooks/useOnMount";
import useUserSkills from "@/hooks/useUserSkills";
import AdminSkillsTable from "@/sections/skills/AdminSkillsTable";
import GroupFilter, { useGroupFilter } from "@/sections/skills/GroupFilter";
import { AdminListLayout } from "@/sections/customize/CustomizeList";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import CustomizeSkillPage from "@/sections/customize/CustomizeSkillPage";
import SkillCreatePages from "@/sections/customize/SkillCreatePages";
import SkillReviewRequests from "@/sections/skills/SkillReviewRequests";
import SkillLimitUsersBanner from "@/sections/skills/SkillLimitUsersBanner";
import SkillPublishingCard from "@/sections/skills/SkillPublishingCard";
import type { CustomSkill } from "@/lib/skills/types";
import { refreshSkillListsChecked } from "@/lib/skills/cache";
import { useSettings } from "@/lib/settings/hooks";
import { usePluginEnablement } from "@/lib/skills/hooks";
import {
  adminSkillHref,
  pluginSkillHref,
  newSkillHref,
  uploadSkillHref,
} from "@/lib/customize/paths";

export default function AdminSkillsPage() {
  const openId = useParams<{ id?: string }>().id;
  const creating = usePathname().endsWith("/new");
  const t = useTranslations("skills");
  const bulkCopy = useTranslations("skills.bulk");
  const { isGlobalHolder: canManageOrgSkills } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  const { appName } = useSettings();
  const navigation = useNavigation();
  const { data, error, isLoading, refresh } = useUserSkills();
  const { mutate, cache } = useSWRConfig();
  function revalidateSkills() {
    return refreshSkillListsChecked(mutate, cache).then((ok) => {
      if (!ok) toast.error(t("page.toasts.listRefreshFailed"));
    });
  }
  const [searchQuery, setSearchQuery] = useState("");
  const [libraryOnly, setLibraryOnly] = useState(false);
  const [shareTarget, setShareTarget] = useState<CustomSkill | null>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  useOnMount(() => {
    searchInputRef.current?.focus();
  });

  // Each skill, and each skill of a plugin as its own row: the row takes
  // the plugin's access, and opens the skill on the plugin's page.
  const [items, pluginRows] = useMemo(() => {
    const rows = new Map<string, { plugin: CustomSkill; path: string }>();
    const list: CustomSkill[] = [];
    const customs = (data?.customs ?? []).filter(
      (skill): skill is CustomSkill => skill.source === "custom"
    );
    for (const skill of customs) {
      if (skill.kind !== "plugin") {
        list.push(skill);
        continue;
      }
      for (const entry of skill.plugin?.skills ?? []) {
        const id = `${skill.id}/${entry.path}`;
        rows.set(id, { plugin: skill, path: entry.path });
        list.push({
          ...skill,
          id,
          name: entry.name,
          description: entry.description,
        });
      }
    }
    list.sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
    );
    return [list, rows] as const;
  }, [data]);
  const hasAny = items.length > 0;
  const enablement = usePluginEnablement(refresh);

  const groupFilter = useGroupFilter(items);

  // The Organization library is the published skills; All adds the
  // private ones.
  const organizationLibrary = t("adminTable.organizationLibrary");
  const hasLibrary = items.some(
    (item) => item.published_version_number !== null
  );
  // With no published skill the pill is gone, so the filter resets to All.
  if (libraryOnly && !hasLibrary) setLibraryOnly(false);
  const visibleItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return items.filter(
      (item) =>
        (!libraryOnly || item.published_version_number !== null) &&
        groupFilter.matches(item) &&
        (!q ||
          [
            item.name,
            item.description,
            item.owner?.email ?? "",
            item.published_version_number !== null ? organizationLibrary : "",
            ...item.group_summaries.map((summary) => summary.group_name),
            pluginRows.get(item.id)?.plugin.name ?? "",
          ].some((field) => field.toLowerCase().includes(q)))
    );
  }, [
    groupFilter.matches,
    libraryOnly,
    items,
    pluginRows,
    searchQuery,
    organizationLibrary,
  ]);

  const bulk = usePluginBulkActions({
    // A plugin's skills change with their plugin, on the Plugins page.
    items: visibleItems.filter((item) => !pluginRows.has(item.id)),
    enablement,
    noun: "skill",
  });

  // A skill and the create pages are subpages in place of the list.
  if (creating)
    return <SkillCreatePages onImported={() => void revalidateSkills()} />;
  if (openId)
    return <CustomizeSkillPage key={openId} skillId={openId} from="admin" />;

  return (
    <AdminListLayout
      icon={ADMIN_ROUTES.SKILLS.icon}
      tab="skills"
      testId="SkillsPage/container"
      description={bulkCopy("adminDescription")}
      sources={
        hasLibrary ? [{ value: "library", title: organizationLibrary }] : []
      }
      source={libraryOnly ? "library" : null}
      onSource={(next) => {
        if (bulk.busy) return;
        setLibraryOnly(next !== null);
        bulk.reset();
      }}
      controls={[
        <Dropdown key="primary">
          <Dropdown.Trigger asChild>
            <Button icon={SvgPlus}>{t("page.createMenu.trigger.label")}</Button>
          </Dropdown.Trigger>
          <Dropdown.Data
            label={t("page.createMenu.trigger.label")}
            items={[
              {
                kind: "action",
                id: "scratch",
                icon: SvgEdit,
                title: t("page.createMenu.scratch.title"),
                description: t("page.createMenu.scratch.description", {
                  appName,
                }),
                onSelect: () => navigation.go(newSkillHref(undefined, "admin")),
              },
              {
                kind: "action",
                id: "upload",
                icon: SvgUploadCloud,
                title: t("page.createMenu.upload.title"),
                description: t("page.createMenu.upload.description"),
                onSelect: () => navigation.go(uploadSkillHref("admin")),
              },
            ]}
          />
        </Dropdown>,
      ]}
    >
      {canManageOrgSkills && <SkillLimitUsersBanner />}
      {canManageOrgSkills && (
        <SkillReviewRequests onReviewed={() => void revalidateSkills()} />
      )}
      {bulk.failures}

      {isLoading && <IconLoader />}

      {error && !isLoading && (
        <MessageCard
          variant="error"
          title={t("page.loadError.title")}
          description={t("page.loadError.description")}
        />
      )}

      {!isLoading && !error && (
        <Section height="auto" alignItems="stretch">
          <AdminSkillsTable
            skills={visibleItems}
            bulk={bulk}
            onOpen={(skill) => {
              const row = pluginRows.get(skill.id);
              navigation.go(
                row
                  ? pluginSkillHref(row.plugin.id, row.path, "admin")
                  : adminSkillHref(skill.id)
              );
            }}
            pluginOf={(skill) => pluginRows.get(skill.id)?.plugin.name ?? null}
            onShare={setShareTarget}
            onDelete={(skill) => bulk.confirmDelete([skill])}
            search={{
              value: searchQuery,
              onChange: (next) => {
                setSearchQuery(next);
                bulk.reset();
              },
              placeholder: t("page.search.placeholder"),
              ref: searchInputRef,
              readOnly: bulk.busy,
            }}
            filters={
              groupFilter.groups.length > 0 && (
                <GroupFilter
                  filter={groupFilter}
                  disabled={bulk.busy}
                  onChange={bulk.reset}
                />
              )
            }
            actions={bulk.toolbarActions}
            emptyState={
              <IllustrationContent
                illustration={SvgNoResult}
                title={
                  hasAny
                    ? t("page.empty.noMatches.title")
                    : t("page.empty.noSkills.title")
                }
                description={
                  !hasAny
                    ? t("page.empty.noSkills.description")
                    : groupFilter.active !== null
                      ? t("page.empty.noMatches.groupDescription")
                      : t("page.empty.noMatches.description")
                }
              />
            }
          />
        </Section>
      )}
      {canManageOrgSkills && <SkillPublishingCard />}

      {bulk.modals}

      {shareTarget && (
        <ShareSkillModal
          mode="edit"
          skillId={shareTarget.id}
          fallbackTitle={shareTarget.name}
          open
          onClose={() => setShareTarget(null)}
          onSaved={() => void revalidateSkills()}
        />
      )}
    </AdminListLayout>
  );
}

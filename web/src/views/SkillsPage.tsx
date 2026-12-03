"use client";

import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import { IconLoader } from "@opal/loaders";
import { useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  Button,
  MessageCard,
  Dropdown,
  InputSingleSelect,
} from "@opal/components";
import { IllustrationContent, Section, toast } from "@opal/layouts";
import SvgNoResult from "@opal/illustrations/no-result";
import { SvgEdit, SvgPlus, SvgUploadCloud, SvgUsers } from "@opal/icons";
import { usePluginBulkActions } from "@/sections/skills/usePluginBulkActions";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import useOnMount from "@/hooks/useOnMount";
import useUserSkills from "@/hooks/useUserSkills";
import AdminSkillsTable from "@/sections/skills/AdminSkillsTable";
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
  const [groupFilter, setGroupFilter] = useState("");
  const [libraryOnly, setLibraryOnly] = useState(false);
  const [shareTarget, setShareTarget] = useState<CustomSkill | null>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  useOnMount(() => {
    searchInputRef.current?.focus();
  });

  const items = useMemo<CustomSkill[]>(
    () =>
      (data?.customs ?? [])
        // Plugins have their own admin page.
        .filter(
          (skill): skill is CustomSkill =>
            skill.source === "custom" && skill.kind !== "plugin"
        )
        .sort((a, b) =>
          a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
        ),
    [data]
  );
  const enablement = usePluginEnablement(refresh);

  // The groups of the summaries the caller may see.
  const groupOptions = useMemo(() => {
    const names = new Map<number, string>();
    for (const item of items) {
      for (const summary of item.group_summaries) {
        names.set(summary.group_id, summary.group_name);
      }
    }
    return Array.from(names, ([id, name]) => ({ id, name })).sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
    );
  }, [items]);
  const activeGroupId =
    groupOptions.find((group) => String(group.id) === groupFilter)?.id ?? null;
  // A group that left every summary after a refresh clears the filter, so it
  // does not come back on when the group returns.
  if (groupFilter !== "" && activeGroupId === null) setGroupFilter("");

  // The Organization library is the published skills; All adds the
  // private ones.
  const organizationLibrary = t("adminTable.organizationLibrary");
  const hasLibrary = items.some(
    (item) => item.published_version_number !== null
  );
  // With no published skill the pill is gone, so the filter falls back to All.
  const libraryActive = libraryOnly && hasLibrary;
  const visibleItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return items.filter(
      (item) =>
        (!libraryActive || item.published_version_number !== null) &&
        (activeGroupId === null ||
          item.group_summaries.some(
            (summary) => summary.group_id === activeGroupId
          )) &&
        (!q ||
          [
            item.name,
            item.description,
            item.owner?.email ?? "",
            item.published_version_number !== null ? organizationLibrary : "",
            ...item.group_summaries.map((summary) => summary.group_name),
          ].some((field) => field.toLowerCase().includes(q)))
    );
  }, [activeGroupId, libraryActive, items, searchQuery, organizationLibrary]);

  const bulk = usePluginBulkActions({
    items: visibleItems,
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
      source={libraryActive ? "library" : null}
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
        <>
          <Section height="auto" alignItems="stretch">
            <AdminSkillsTable
              skills={visibleItems}
              bulk={bulk}
              onOpen={(skill) => navigation.go(adminSkillHref(skill.id))}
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
                groupOptions.length > 0 && (
                  <InputSingleSelect
                    search
                    placeholder={t("groups.filter.placeholder")}
                    value={
                      activeGroupId === null ? "all" : String(activeGroupId)
                    }
                    defaultOption="all"
                    disabled={bulk.busy}
                    options={[
                      {
                        value: "all",
                        title: t("groups.filter.all"),
                        icon: SvgUsers,
                      },
                      ...groupOptions.map((group) => ({
                        value: String(group.id),
                        title: group.name,
                        icon: SvgUsers,
                      })),
                    ]}
                    onValueChange={(value) => {
                      setGroupFilter(value === "all" ? "" : value);
                      bulk.reset();
                    }}
                  />
                )
              }
              actions={bulk.toolbarActions}
              emptyState={
                <IllustrationContent
                  illustration={SvgNoResult}
                  title={
                    items.length === 0
                      ? t("page.empty.noSkills.title")
                      : t("page.empty.noMatches.title")
                  }
                  description={
                    items.length === 0
                      ? t("page.empty.noSkills.description")
                      : activeGroupId !== null
                        ? t("page.empty.noMatches.groupDescription")
                        : t("page.empty.noMatches.description")
                  }
                />
              }
            />
          </Section>
        </>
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

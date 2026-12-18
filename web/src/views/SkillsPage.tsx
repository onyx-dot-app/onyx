"use client";

import { useNavigation, useParams, usePathname } from "@opal/navigation";
import { IconLoader } from "@opal/loaders";
import { useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, MessageCard, Dropdown } from "@opal/components";
import { IllustrationContent, Section } from "@opal/layouts";
import SvgNoResult from "@opal/illustrations/no-result";
import { SvgEdit, SvgPlus, SvgSliders, SvgUploadCloud } from "@opal/icons";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import useOnMount from "@/hooks/useOnMount";
import useUserSkills from "@/hooks/useUserSkills";
import AdminSkillsTable, {
  NO_ADMIN_SKILLS_FILTERS,
  type AdminSkillsFilters,
} from "@/sections/skills/AdminSkillsTable";
import CustomizeLayout from "@/sections/customize/CustomizeLayout";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import CustomizeSkillPage from "@/sections/customize/CustomizeSkillPage";
import { CustomizeEmpty } from "@/sections/customize/CustomizeList";
import SkillCreatePages from "@/sections/customize/SkillCreatePages";
import SkillReviewRequests from "@/sections/skills/SkillReviewRequests";
import SkillLimitUsersBanner from "@/sections/skills/SkillLimitUsersBanner";
import { useSkillName } from "@/lib/customize/hooks";
import type { CustomSkill, Skill } from "@/lib/skills/types";
import { useSettings } from "@/lib/settings/hooks";
import { usePluginEnablement, useRefreshPluginLists } from "@/lib/skills/hooks";
import {
  adminSkillHref,
  pluginHref,
  pluginSkillHref,
  newSkillHref,
  uploadSkillHref,
  pluginAdminPageHref,
} from "@/lib/customize/paths";

export default function AdminSkillsPage() {
  const openId = useParams<{ id?: string }>().id;
  const creating = usePathname().endsWith("/new");
  const t = useTranslations("skills");
  const policyCopy = useTranslations("plugins.policy");
  const { isGlobalHolder: canManageOrgSkills } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  const { appName } = useSettings();
  const navigation = useNavigation();
  const { data, error, isLoading, refresh } = useUserSkills();
  const revalidateSkills = useRefreshPluginLists();
  const [searchQuery, setSearchQuery] = useState("");
  const [filters, setFilters] = useState<AdminSkillsFilters>(
    NO_ADMIN_SKILLS_FILTERS
  );
  const [shareTarget, setShareTarget] = useState<CustomSkill | null>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  useOnMount(() => {
    searchInputRef.current?.focus();
  });

  const skillName = useSkillName();
  const [items, pluginRows] = useMemo(() => {
    const rows = new Map<string, { plugin: Skill; path: string }>();
    const list: Skill[] = [];
    // The built-ins are in Onyx's marketplace. Their rows only open.
    for (const skill of [...(data?.customs ?? []), ...(data?.builtins ?? [])]) {
      if (skill.kind !== "plugin") {
        list.push({ ...skill, name: skillName(skill) });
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
          // The row is one skill, not the whole plugin with its siblings.
          plugin: null,
        });
      }
    }
    list.sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
    );
    return [list, rows] as const;
  }, [data, skillName]);
  const hasAny = items.length > 0;
  const enablement = usePluginEnablement(refresh);

  if (creating) return <SkillCreatePages onImported={revalidateSkills} />;
  if (openId)
    return <CustomizeSkillPage key={openId} skillId={openId} from="admin" />;

  return (
    <CustomizeLayout
      tab="skills"
      testId="SkillsPage/container"
      description={t("page.description")}
      controls={[
        // The organization's skill and plugin settings are one Policy page,
        // the one admin Plugins opens.
        canManageOrgSkills && (
          <Button
            key="policy"
            prominence="tertiary"
            icon={SvgSliders}
            onClick={() => navigation.go(pluginAdminPageHref("policy"))}
          >
            {policyCopy("button")}
          </Button>
        ),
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
        <SkillReviewRequests onReviewed={revalidateSkills} />
      )}
      {isLoading && <IconLoader />}

      {error && !isLoading && (
        <MessageCard
          variant="error"
          title={t("page.loadError.title")}
          description={t("page.loadError.description")}
        />
      )}

      {!isLoading && !error && !hasAny && (
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={t("page.empty.noSkills.title")}
          description={t("page.empty.noSkills.description")}
          action={
            <Button
              icon={SvgEdit}
              onClick={() => navigation.go(newSkillHref(undefined, "admin"))}
            >
              {t("page.createMenu.scratch.title")}
            </Button>
          }
        />
      )}
      {!isLoading && !error && hasAny && (
        <Section height="auto" alignItems="stretch">
          <AdminSkillsTable
            skills={items}
            search={{
              value: searchQuery,
              onChange: setSearchQuery,
              placeholder: t("page.search.placeholder"),
              ref: searchInputRef,
            }}
            filters={filters}
            onFiltersChange={setFilters}
            enablement={enablement}
            noun="skill"
            onOpen={(skill) => {
              const row = pluginRows.get(skill.id);
              navigation.go(
                row
                  ? pluginSkillHref(
                      pluginHref(row.plugin.id, undefined, "admin"),
                      row.path
                    )
                  : adminSkillHref(skill.id)
              );
            }}
            pluginOf={(skill) => pluginRows.get(skill.id)?.plugin.name ?? null}
            onShare={setShareTarget}
            emptyState={(filtered) => (
              <IllustrationContent
                illustration={SvgNoResult}
                title={t("page.empty.noMatches.title")}
                description={
                  filtered
                    ? t("page.empty.noMatches.filterDescription")
                    : t("page.empty.noMatches.description")
                }
              />
            )}
          />
        </Section>
      )}

      {shareTarget && (
        <ShareSkillModal
          mode="edit"
          skillId={shareTarget.id}
          fallbackTitle={shareTarget.name}
          open
          onClose={() => setShareTarget(null)}
          onSaved={revalidateSkills}
        />
      )}
    </CustomizeLayout>
  );
}

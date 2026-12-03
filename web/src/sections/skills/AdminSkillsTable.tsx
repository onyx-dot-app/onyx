"use client";

import type { ReactNode } from "react";

import { useFormatter, useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  Text,
  type TableColumn,
  type SearchableTableSearch,
} from "@opal/components";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import { Content, Section } from "@opal/layouts";
import {
  SvgArrowUpRight,
  SvgMoreHorizontal,
  SvgShare,
  SvgXCircle,
} from "@opal/icons";
import { useInstallationPolicyCopy } from "@/lib/skills/hooks";
import useScreenSize from "@/hooks/useScreenSize";
import { canShareSkill, hasUnpublishedChanges } from "@/lib/skills/sharing";
import type { CustomSkill } from "@/lib/skills/types";
import { skillIcon } from "@/sections/customize/skillIcon";
import type { PluginBulkActions } from "@/sections/skills/usePluginBulkActions";

interface AdminSkillsTableProps {
  skills: CustomSkill[];
  bulk: Pick<PluginBulkActions, "selectedIds" | "select" | "busy">;
  onOpen: (skill: CustomSkill) => void;
  onShare: (skill: CustomSkill) => void;
  onDelete: (skill: CustomSkill) => void;
  /** The table's name. @default "Custom skills" */
  label?: string;
  /** Whether a row can be selected. @default every row */
  canSelect?: (skill: CustomSkill) => boolean;
  /** The search bar above the rows, with its filters and bulk actions. */
  search?: SearchableTableSearch;
  filters?: ReactNode;
  actions?: ReactNode;
  emptyState?: ReactNode;
}

export default function AdminSkillsTable({
  skills,
  bulk,
  onOpen,
  onShare,
  onDelete,
  label,
  canSelect,
  search,
  filters,
  actions,
  emptyState,
}: AdminSkillsTableProps) {
  const t = useTranslations("skills.adminTable");
  const skillCopy = useTranslations("skills");
  const tagCopy = useTranslations("customize.skills.tag");
  const cardCopy = useTranslations("cards");
  const format = useFormatter();
  const policyCopy = useInstallationPolicyCopy();
  const menuCopy = useTranslations("customize.skills.menu");
  const { isMobile } = useScreenSize();

  const columns: TableColumn<CustomSkill>[] = [
    {
      kind: "qualifier",
      selectLabel: (skill) => t("select", { name: skill.name }),
      canSelect,
    },
    {
      kind: "data",
      field: "name",
      title: t("columns.name"),
      weight: 42,
      truncate: true,
      cell: (name, skill) => (
        <AdminNameCell
          icon={skillIcon(skill)}
          title={name}
          description={skill.description}
          badge={
            skill.is_valid === false
              ? { title: tagCopy("invalid"), color: "error" }
              : skill.installation_policy === "REQUIRED"
                ? { title: tagCopy("required"), color: "info" }
                : skill.pending_version_number !== null
                  ? { title: tagCopy("pending"), color: "warning" }
                  : hasUnpublishedChanges(skill)
                    ? {
                        title: cardCopy("skill.tags.unpublished.label"),
                        color: "warning",
                      }
                    : undefined
          }
        />
      ),
    },
    {
      kind: "display",
      id: "version",
      title: t("columns.version"),
      width: { weight: 10 },
      cell: (skill) => (
        <Text font="main-ui-body" color="text-03" maxLines={1}>
          {t("version", {
            current: skill.current_version_number ?? 1,
            published:
              skill.published_version_number === null
                ? "none"
                : String(skill.published_version_number),
          })}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "audience",
      title: t("columns.audience"),
      width: { weight: 26 },
      cell: (skill) => (
        <Section gap={0} alignItems="stretch" height="auto">
          <Text
            font="main-ui-body"
            color="text-03"
            maxLines={1}
            overflowTooltip
          >
            {skill.public_permission === null
              ? skill.is_personal
                ? (skill.owner?.email ?? t("private"))
                : t("shared")
              : policyCopy.label(skill.installation_policy, {
                  scope: "skill",
                  policy: skill.default_installation_policy,
                })}
          </Text>
          {skill.group_summaries.length > 0 && (
            <Text
              font="secondary-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
              {skillCopy("groups.card", {
                groups: format.list(
                  skill.group_summaries.map((summary) =>
                    summary.installation_policy === null
                      ? summary.group_name
                      : skillCopy("groups.entry", {
                          name: summary.group_name,
                          policy: policyCopy.label(summary.installation_policy),
                        })
                  )
                ),
              })}
            </Text>
          )}
        </Section>
      ),
    },
    {
      kind: "actions",
      cell: (skill) => (
        <Section
          width="auto"
          height="auto"
          onClick={(event) => event.stopPropagation()}
        >
          <Dropdown align="end" width={40}>
            <Dropdown.Trigger asChild>
              <Button
                size="sm"
                prominence="tertiary"
                icon={SvgMoreHorizontal}
                aria-label={t("menu", { name: skill.name })}
                tooltip={t("menu", { name: skill.name })}
              />
            </Dropdown.Trigger>
            <Dropdown.Data
              label={t("menu", { name: skill.name })}
              items={[
                {
                  kind: "action",
                  id: "open",
                  icon: SvgArrowUpRight,
                  title: t("viewDetails"),
                  onSelect: () => onOpen(skill),
                },
                ...(canShareSkill(skill)
                  ? [
                      {
                        kind: "action" as const,
                        id: "share",
                        icon: SvgShare,
                        title: t("share"),
                        onSelect: () => onShare(skill),
                      },
                    ]
                  : []),
                {
                  kind: "group",
                  items: [
                    {
                      kind: "action",
                      id: "delete",
                      icon: SvgXCircle,
                      title: menuCopy("uninstall"),
                      danger: true,
                      disabled: !skill.can_delete,
                      onSelect: () => onDelete(skill),
                    },
                  ],
                },
              ]}
            />
          </Dropdown>
        </Section>
      ),
    },
  ];
  // A phone has no room for the detail columns: the name and menu.
  const phoneColumns = columns
    .filter((column) => column.kind !== "display")
    .map((column) =>
      column.kind === "data" ? { ...column, weight: 100 } : column
    );

  return (
    <AdminTable
      label={label ?? t("label")}
      items={skills}
      columns={isMobile ? phoneColumns : columns}
      getRowId={(skill) => skill.id}
      initialColumnVisibility={{ version: false }}
      selectionBehavior="multi-select"
      values={bulk.selectedIds}
      onSelectionChange={bulk.select}
      onRowClick={onOpen}
      getRowLabel={(skill) => t("open", { name: skill.name })}
      emptyState={emptyState}
      {...(search ? { search, filters, actions } : {})}
    />
  );
}

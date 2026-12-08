"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  Text,
  type TableColumn,
  type SearchableTableSearch,
} from "@opal/components";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import MoreMenu from "@/sections/customize/MoreMenu";
import { SvgArrowUpRight, SvgShare, SvgXCircle } from "@opal/icons";
import { useSkillAudience } from "@/sections/skills/useSkillAudience";
import useScreenSize from "@/hooks/useScreenSize";
import {
  canManageSkill,
  canShareSkill,
  hasUnpublishedChanges,
} from "@/lib/skills/sharing";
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
  /** The plugin of a row that is one skill of a plugin; that row only
   * opens, and its plugin page shares and uninstalls it. */
  pluginOf?: (skill: CustomSkill) => string | null;
  /** The search bar above the rows, with its filters and bulk actions. */
  search: SearchableTableSearch;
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
  pluginOf = () => null,
  search,
  filters,
  actions,
  emptyState,
}: AdminSkillsTableProps) {
  const t = useTranslations("skills.adminTable");
  const tagCopy = useTranslations("customize.skills.tag");
  const cardCopy = useTranslations("cards");
  const audience = useSkillAudience();
  const menuCopy = useTranslations("customize.skills.menu");
  const sourceCopy = useTranslations("customize.skills");
  const { isMobile } = useScreenSize();

  const columns: TableColumn<CustomSkill>[] = [
    {
      kind: "qualifier",
      selectLabel: (skill) => t("select", { name: skill.name }),
      // The bulk actions change a whole plugin, and need edit access.
      selectDisabledReason: (skill) => {
        const plugin = pluginOf(skill);
        if (plugin !== null) return t("selectReason.pluginSkill", { plugin });
        if (!canManageSkill(skill))
          return t("selectReason.noEditAccess", { kind: skill.kind });
        return null;
      },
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
          description={withPlugin(skill)}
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
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {audience.label(skill)}
        </Text>
      ),
    },
    {
      kind: "actions",
      cell: (skill) => (
        <MoreMenu
          label={t("menu", { name: skill.name })}
          items={[
            {
              kind: "action",
              id: "open",
              icon: SvgArrowUpRight,
              title: t("viewDetails"),
              onSelect: () => onOpen(skill),
            },
            ...(pluginOf(skill) === null && canShareSkill(skill)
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
            ...(pluginOf(skill) !== null
              ? []
              : [
                  {
                    kind: "group" as const,
                    items: [
                      {
                        kind: "action" as const,
                        id: "delete",
                        icon: SvgXCircle,
                        title: menuCopy("uninstall"),
                        danger: true,
                        disabled: !skill.can_delete,
                        onSelect: () => onDelete(skill),
                      },
                    ],
                  },
                ]),
          ]}
        />
      ),
    },
  ];
  function withPlugin(skill: CustomSkill): string {
    const plugin = pluginOf(skill);
    return plugin === null
      ? skill.description
      : sourceCopy("subtitle", {
          source: sourceCopy("source.plugin", { name: plugin }),
          description: skill.description,
        });
  }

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
      search={search}
      filters={filters}
      actions={actions}
    />
  );
}

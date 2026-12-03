"use client";

import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  SearchableTable,
  Table,
  Text,
  type BadgeProps,
  type DataTableProps,
  type DropdownMenuItem,
  type SearchableTableProps,
} from "@opal/components";
import { SvgMoreHorizontal } from "@opal/icons";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";

/** The rows one page of an admin list shows. */
export const ADMIN_PAGE_SIZE = 10;

type AdminTableProps<TData> =
  | DataTableProps<TData>
  | SearchableTableProps<TData>;

/** The table of the admin Skills, Integrations and Plugins pages: rows
 * resting on the page with dividers, ten to a page, and with `search`, the
 * search bar above them with the selected count at its start. */
export default function AdminTable<TData>(props: AdminTableProps<TData>) {
  const bulkCopy = useTranslations("skills.bulk");
  const shared = {
    appearance: "list",
    pageSize: ADMIN_PAGE_SIZE,
    // The bar above shows the count, so the footer is only the pages.
    footer: { selectionSummary: false },
  } as const;
  if (!("search" in props)) return <Table {...shared} {...props} />;
  const selected = props.values?.size ?? 0;
  return (
    <SearchableTable
      {...shared}
      summary={
        selected > 0 && (
          <Text font="main-ui-action" color="text-04">
            {bulkCopy("selected", { count: selected })}
          </Text>
        )
      }
      {...props}
    />
  );
}

interface AdminBulkMenuProps {
  items: DropdownMenuItem[];
  /** With nothing selected the menu stays in place, disabled, so the search
   * beside it does not move. */
  disabled: boolean;
}

/** The "…" menu of actions for the selected rows of an admin table. */
export function AdminBulkMenu({ items, disabled }: AdminBulkMenuProps) {
  const bulkCopy = useTranslations("skills.bulk");
  return (
    <Dropdown align="end" width={40} disabled={disabled}>
      <Dropdown.Trigger asChild>
        <Button
          size="sm"
          prominence="tertiary"
          icon={SvgMoreHorizontal}
          aria-label={bulkCopy("moreActions")}
          tooltip={bulkCopy("moreActions")}
          disabled={disabled}
        />
      </Dropdown.Trigger>
      <Dropdown.Data label={bulkCopy("moreActions")} items={items} />
    </Dropdown>
  );
}

interface AdminNameCellProps {
  icon: IconFunctionComponent;
  title: string | RichStr;
  description?: string | RichStr;
  badge?: BadgeProps | BadgeProps[];
}

/** The name cell of an admin table: the icon centred on the title and
 * description, so a logo sits in the middle of the row. */
export function AdminNameCell({
  icon: Icon,
  title,
  description,
  badge,
}: AdminNameCellProps) {
  return (
    <Section flexDirection="row" alignItems="center" gap={0.75} height="auto">
      <div className="shrink-0">
        <Icon size={20} />
      </div>
      <div className="min-w-0 flex-1">
        <Content
          title={title}
          description={description}
          badge={badge}
          titleMaxLines={1}
          descriptionMaxLines={1}
        />
      </div>
    </Section>
  );
}

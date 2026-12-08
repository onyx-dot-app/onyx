"use client";

import { useTranslations } from "next-intl";
import {
  SearchableTable,
  Text,
  type BadgeProps,
  type SearchableTableProps,
} from "@opal/components";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";

/** The table of the admin Skills, Integrations and Plugins pages: rows
 * resting on the page with dividers, ten to a page, and the search bar above
 * them with the selected count at its start. */
export default function AdminTable<TData>(props: SearchableTableProps<TData>) {
  const bulkCopy = useTranslations("skills.bulk");
  const selected = props.values?.size ?? 0;
  return (
    <SearchableTable
      appearance="list"
      pageSize={10}
      // The bar above shows the count, so the footer is only the pages.
      footer={{ selectionSummary: false }}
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

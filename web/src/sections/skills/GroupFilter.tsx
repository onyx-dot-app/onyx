"use client";

import { useCallback, useMemo } from "react";
import { useTranslations } from "next-intl";
import { InputSingleSelect } from "@opal/components";
import { SvgUsers } from "@opal/icons";

interface GroupSummaryRef {
  group_id: number;
  group_name: string;
}

interface GroupedItem {
  group_summaries?: readonly GroupSummaryRef[];
}

/** A filter on the groups that the admin tables' skills, plugins, and
 * integrations show. `active` is `selected` while some item is in that group,
 * else null for all groups. */
export function useGroupFilter(
  items: readonly GroupedItem[],
  selected: number | null
) {
  const groups = useMemo(() => {
    const names = new Map<number, string>();
    for (const item of items)
      for (const summary of item.group_summaries ?? [])
        names.set(summary.group_id, summary.group_name);
    return Array.from(names, ([id, name]) => ({ id, name })).sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
    );
  }, [items]);
  const active = groups.some((group) => group.id === selected)
    ? selected
    : null;
  const matches = useCallback(
    (item: GroupedItem) =>
      active === null ||
      (item.group_summaries ?? []).some(
        (summary) => summary.group_id === active
      ),
    [active]
  );
  return { groups, active, matches };
}

interface GroupFilterProps {
  filter: ReturnType<typeof useGroupFilter>;
  disabled?: boolean;
  /** The chosen group, or null for all groups. */
  onChange: (group: number | null) => void;
}

/** The group select of an admin table. */
export default function GroupFilter({
  filter,
  disabled,
  onChange,
}: GroupFilterProps) {
  const t = useTranslations("skills.groups.filter");
  return (
    <InputSingleSelect
      search
      placeholder={t("placeholder")}
      value={filter.active === null ? "all" : String(filter.active)}
      defaultOption="all"
      disabled={disabled}
      options={[
        { value: "all", title: t("all"), icon: SvgUsers },
        ...filter.groups.map((group) => ({
          value: String(group.id),
          title: group.name,
          icon: SvgUsers,
        })),
      ]}
      onValueChange={(value) =>
        onChange(value === "all" ? null : Number(value))
      }
    />
  );
}

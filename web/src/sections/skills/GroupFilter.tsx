"use client";

import { useCallback, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { InputSingleSelect } from "@opal/components";
import { SvgUsers } from "@opal/icons";
import type { SkillGroupSummary } from "@/lib/skills/types";

interface GroupedItem {
  group_summaries: SkillGroupSummary[];
}

/** A filter on the groups that the admin tables' skills and plugins show.
 * `active` is the selected group, or null for all groups. */
export function useGroupFilter(items: readonly GroupedItem[]) {
  const [selected, setSelected] = useState<number | null>(null);
  const groups = useMemo(() => {
    const names = new Map<number, string>();
    for (const item of items)
      for (const summary of item.group_summaries)
        names.set(summary.group_id, summary.group_name);
    return Array.from(names, ([id, name]) => ({ id, name })).sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { sensitivity: "base" })
    );
  }, [items]);
  // A group that left every item after a refresh clears the filter, so it
  // does not come back on when the group returns.
  const active = groups.some((group) => group.id === selected)
    ? selected
    : null;
  if (selected !== null && active === null) setSelected(null);
  const matches = useCallback(
    (item: GroupedItem) =>
      active === null ||
      item.group_summaries.some((summary) => summary.group_id === active),
    [active]
  );
  return { groups, active, select: setSelected, matches };
}

interface GroupFilterProps {
  filter: ReturnType<typeof useGroupFilter>;
  disabled?: boolean;
  onChange?: () => void;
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
      onValueChange={(value) => {
        filter.select(value === "all" ? null : Number(value));
        onChange?.();
      }}
    />
  );
}

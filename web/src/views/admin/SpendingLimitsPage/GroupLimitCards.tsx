"use client";

import { useTranslations } from "next-intl";
import type { SelectOption } from "@opal/components";
import type { RichStr } from "@opal/types";
import { SvgUser, SvgUsers } from "@opal/icons";
import type {
  CardPath,
  GroupSpendingLimitCards,
} from "@/lib/spendingLimits/types";
import LimitCard from "@/views/admin/SpendingLimitsPage/LimitCard";

export enum GroupCardKind {
  POOL = "pool",
  PER_MEMBER = "perMember",
}

export const KIND_ICON = {
  [GroupCardKind.POOL]: SvgUsers,
  [GroupCardKind.PER_MEMBER]: SvgUser,
};

export function groupCardPath(groupId: number, kind: GroupCardKind): CardPath {
  return kind === GroupCardKind.POOL
    ? `groups/${groupId}/pool`
    : `groups/${groupId}/per-member`;
}

interface GroupCardProps {
  groupId: number;
  cards: GroupSpendingLimitCards;
  title: string | RichStr;
  description: string | RichStr;
  /** Names the group in the edit modal, where the card has no group title. */
  groupName?: string;
  /** Per-member limits can raise a member above the workspace limit, so only
   *  an admin changes them. */
  canEditPerMember: boolean;
  modelOptions: SelectOption[];
  unpricedModelIds: readonly number[];
  onSaved: () => void;
  onAdd?: () => void;
  "data-testid"?: string;
}

/** A group's shared budget and per-member limits in one card. */
export function GroupCard({
  groupId,
  cards,
  groupName,
  canEditPerMember,
  ...props
}: GroupCardProps) {
  const t = useTranslations("admin.spendingLimits.groups");
  return (
    <LimitCard
      {...props}
      icon={SvgUsers}
      parts={Object.values(GroupCardKind).map((kind) => {
        const pool = kind === GroupCardKind.POOL;
        const label = t(`${kind}.title`);
        return {
          path: groupCardPath(groupId, kind),
          card: pool ? cards.pool : cards.per_member,
          label,
          modalDescription: groupName ? `${groupName} • ${label}` : label,
          showUsage: pool,
          canEdit: pool || canEditPerMember,
          readOnlyNote: pool ? undefined : t("perMember.adminOnly"),
        };
      })}
    />
  );
}

"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Collapsible, Text } from "@opal/components";
import { Disabled } from "@opal/core";
import type { RichStr } from "@opal/types";
import { PageLoader } from "@opal/loaders";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  useGroupSpendingLimits,
  useModelOptions,
} from "@/lib/spendingLimits/hooks";
import { Permission } from "@/lib/types";
import { usePlans } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import LimitModal from "@/views/admin/SpendingLimitsPage/LimitModal";
import {
  GroupCard,
  GroupCardKind,
} from "@/views/admin/SpendingLimitsPage/GroupLimitCards";
import { usePlaygroundRestriction } from "@/lib/playground/hooks";
import { PlaygroundRestrictedFeature } from "@/lib/playground/types";
import { PlaygroundRestrictedNotice } from "@/sections/admin/PlaygroundRestrictedPage";

interface GroupSpendingLimitsSectionProps {
  groupId: number;
  /** Below Enterprise, or for a caller who doesn't manage the group. */
  disabled: boolean;
  disabledTooltip: string | RichStr;
}

/** The group's pool and per-member cards. Each card saves on its own, apart
 *  from the group form. */
export default function GroupSpendingLimitsSection({
  groupId,
  disabled,
  disabledTooltip,
}: GroupSpendingLimitsSectionProps) {
  const t = useTranslations("admin.spendingLimits");
  const plans = usePlans();
  const { isGlobalHolder: isAdmin } = usePermissionAuthority(
    Permission.FULL_ADMIN_PANEL_ACCESS
  );
  // On the playground Onyx sets the limits, so the budgets give way to why.
  // Nothing loads until the settings say whether that applies.
  const restriction = usePlaygroundRestriction(
    PlaygroundRestrictedFeature.SPENDING_LIMITS
  );
  const live = !disabled && restriction.known && !restriction.restricted;
  const { data, error, mutate } = useGroupSpendingLimits(live ? groupId : null);
  const modelOptions = useModelOptions();
  const [adding, setAdding] = useState(false);

  if (restriction.restricted) {
    return (
      <Collapsible
        title={t("groupPage.title")}
        description={t("groupPage.description")}
      >
        <PlaygroundRestrictedNotice
          title={restriction.title}
          description={restriction.description}
          action={restriction.action}
        />
      </Collapsible>
    );
  }

  function body() {
    if (!live) return null;
    if (error) {
      return <Text color="status-error-05">{t("page.loadFailed")}</Text>;
    }
    if (!data) return <PageLoader />;
    const unpriced = data.unpriced_model_configuration_ids ?? [];
    const hasLimits =
      data.pool.limits.length > 0 || data.per_member.limits.length > 0;
    return (
      <>
        <GroupCard
          groupId={groupId}
          cards={data}
          title={t("groups.title")}
          description={
            hasLimits ? t("groupPage.description") : t("groups.empty")
          }
          canEditPerMember={isAdmin}
          modelOptions={modelOptions}
          unpricedModelIds={unpriced}
          onSaved={() => void mutate()}
          onAdd={() => setAdding(true)}
        />
        {adding && (
          <LimitModal
            target={{
              kind: "group",
              groups: [],
              cardsOf: () => data,
              groupId,
              kinds: isAdmin
                ? Object.values(GroupCardKind)
                : [GroupCardKind.POOL],
            }}
            modelOptions={modelOptions}
            unpricedModelIds={unpriced}
            onClose={() => setAdding(false)}
            onSaved={() => void mutate()}
          />
        )}
      </>
    );
  }

  return (
    <Collapsible
      title={t("groupPage.title")}
      description={t("groupPage.description")}
      tag={disabled ? plans[Tier.ENTERPRISE].tag : undefined}
    >
      <Disabled disabled={disabled} tooltip={disabledTooltip}>
        <div>{body()}</div>
      </Disabled>
    </Collapsible>
  );
}

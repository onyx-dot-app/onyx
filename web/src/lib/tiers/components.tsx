"use client";

import { PlanBadge, type PlanBadgeProps } from "@/lib/badges/components";

export type PlanTagProps = PlanBadgeProps;

/** A plan's badge. */
export function PlanTag(props: PlanTagProps) {
  return <PlanBadge {...props} />;
}

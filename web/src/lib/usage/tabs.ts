/** The tabs of the Usage & Analytics page, in order. The URL holds one as `?tab=`. */
export const USAGE_TABS = ["usage", "analytics", "reports"] as const;
export type UsageTab = (typeof USAGE_TABS)[number];

export function parseUsageTab(value: string | null): UsageTab {
  return USAGE_TABS.find((tab) => tab === value) ?? "usage";
}

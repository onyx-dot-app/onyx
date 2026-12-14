"use client";

import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useTranslations } from "next-intl";
import { InputDateRangePicker } from "@opal/components";
import { useTimeRange } from "@/lib/usage/hooks";
import PerUserUsagePanel from "@/views/admin/PerUserUsagePanel";
import SystemUsagePanel from "@/views/admin/SystemUsagePanel";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { Divider, MessageCard } from "@opal/components";
import { useSettings } from "@/lib/settings/hooks";
import { SettingsLayouts } from "@opal/layouts";

const route = ADMIN_ROUTES.USAGE;

export default function UsagePage() {
  const t = useTranslations("admin.usage");
  const adminRouteTitle = useAdminRouteTitle();
  const [timeRange, setTimeRange] = useTimeRange();
  const { is_playground } = useSettings();

  return (
    <SettingsLayouts.Root width="lg">
      <SettingsLayouts.Header
        icon={route.icon}
        title={adminRouteTitle(route)}
        description={t("page.description")}
        divider
        actions={[
          <InputDateRangePicker
            key="primary"
            value={timeRange}
            onValueChange={(value) => {
              if (!value) return;
              setTimeRange((previous) => ({
                ...value,
                selectValue: previous.selectValue,
              }));
            }}
            size="sm"
          />,
        ]}
      >
        {is_playground && (
          <MessageCard
            variant="info"
            title={t("playgroundNote.title")}
            description={t("playgroundNote.description")}
          />
        )}
      </SettingsLayouts.Header>
      <SettingsLayouts.Body>
        <PerUserUsagePanel timeRange={timeRange} />
        <Divider />
        <SystemUsagePanel timeRange={timeRange} />
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
